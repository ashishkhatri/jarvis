"""Jarvis's long-term memory, in one SQLite file.

Tables
- facts:     short, lasting facts about the user. Always included in the prompt.
- notes:     anything else worth keeping. Searched on demand (full-text search).
- messages:  the conversation log, including tool calls, for context and debugging.
- approvals: actions waiting for the user's OK.
- reminders: scheduled reminders (delivered by the scheduler in Phase 5).
- routines:  repeating reminders and the morning briefing.
- events:    the calendar (Jarvis is the calendar of record; see events.py).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    text, content='notes', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO notes_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session TEXT NOT NULL,
    role TEXT NOT NULL,          -- user | assistant | tool
    content TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session, id);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,           -- JSON
    status TEXT NOT NULL,         -- pending | approved | denied | failed
    result TEXT,
    created TEXT NOT NULL,
    decided TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY,
    due_utc TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL,         -- pending | delivered | cancelled | missed
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,           -- briefing | reminder
    text TEXT NOT NULL,           -- what to remind about (reminder) or a label (briefing)
    time TEXT NOT NULL,           -- local HH:MM
    days TEXT NOT NULL,           -- e.g. mon,tue,wed or daily / weekdays / weekends
    skip_dates TEXT NOT NULL DEFAULT '[]',   -- ISO dates to skip
    extra_dates TEXT NOT NULL DEFAULT '[]',  -- ISO dates to run even if not a normal day
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run TEXT                 -- ISO date it last ran
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    start TEXT NOT NULL,          -- local wall time in `tz`: YYYY-MM-DDTHH:MM, or YYYY-MM-DD if all day
    end TEXT NOT NULL,            -- same format; for all-day events the day AFTER the last day
    all_day INTEGER NOT NULL DEFAULT 0,
    tz TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    rrule TEXT,                   -- iCalendar RRULE (without "RRULE:") for repeating events
    exdates TEXT NOT NULL DEFAULT '[]',  -- skipped occurrences (their local start)
    alert_minutes INTEGER,        -- spoken heads-up this many minutes before; NULL = default
    first_utc TEXT NOT NULL,      -- start of the first occurrence (UTC), for range queries
    last_utc TEXT,                -- end of the last occurrence (UTC); NULL = repeats forever
    calendar TEXT NOT NULL DEFAULT 'Jarvis',
    uid TEXT,                     -- iCalendar UID, so a re-import updates instead of duplicating
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_range ON events(first_utc, last_utc);
CREATE TABLE IF NOT EXISTS event_alerts (
    event_id INTEGER NOT NULL,
    occurrence TEXT NOT NULL,
    PRIMARY KEY (event_id, occurrence)
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_WORD = re.compile(r"[\w']+", re.UNICODE)


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fts_query(text: str) -> str | None:
    """Turn free text into a safe FTS5 query: any of the words, prefix-matched."""
    words = [w for w in _WORD.findall(text.lower()) if len(w) > 1]
    if not words:
        return None
    return " OR ".join(f'"{w}"*' for w in words[:12])


class Memory:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(reminders)")}
        if "kind" not in cols:  # reminder | followup
            self._db.execute("ALTER TABLE reminders ADD COLUMN kind TEXT NOT NULL DEFAULT 'reminder'")
        rcols = {r[1] for r in self._db.execute("PRAGMA table_info(routines)")}
        if "skip_holidays" not in rcols:
            self._db.execute("ALTER TABLE routines ADD COLUMN skip_holidays INTEGER NOT NULL DEFAULT 0")
        self._db.commit()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    # --- facts -----------------------------------------------------------
    @staticmethod
    def _fact_words(text: str) -> tuple[set[str], set[str]]:
        import re

        words = set(re.findall(r"[a-z0-9']+", text.lower()))
        names = {w.removesuffix("'s") for w in re.findall(r"\b[A-Z][a-zA-Z'-]{2,}\b", text)} - Memory._NOT_NAMES
        return words, names

    @classmethod
    def _same_fact(cls, a: str, b: str) -> bool:
        """'The user has a pet named Tiger' and 'The user has a cat named Tiger' are one fact."""
        wa, na = cls._fact_words(a)
        wb, nb = cls._fact_words(b)
        if not na or not nb or not (na <= nb or nb <= na):
            return False
        return len(wa & wb) / max(1, len(wa | wb)) >= 0.6 or wa <= wb or wb <= wa

    def add_fact(self, text: str) -> int:
        """Save a key fact; an older version of the same fact is replaced, not duplicated."""
        text = text.strip()
        for row in self.list_facts():
            if self._same_fact(row["text"], text):
                self._exec("UPDATE facts SET text=?, created=? WHERE id=?", (text, now_utc(), row["id"]))
                return row["id"]
        return self._exec("INSERT INTO facts(text, created) VALUES (?, ?)", (text, now_utc())).lastrowid

    def tidy_facts(self) -> int:
        """Merge duplicate key facts already saved (keeps the newest wording). Returns how many went."""
        rows = list(self.list_facts())
        removed = 0
        for i, older in enumerate(rows):
            for newer in rows[i + 1:]:
                if self._same_fact(older["text"], newer["text"]):
                    self._exec("DELETE FROM facts WHERE id=?", (older["id"],))
                    removed += 1
                    break
        return removed

    def search_facts(self, query: str) -> list[sqlite3.Row]:
        import re

        words = {w.rstrip("s") for w in re.findall(r"[a-z0-9']+", query.lower()) if len(w) > 2}
        broad = {"household", "family", "everyone", "everybody", "people", "pet", "animal", "home", "me", "user"}
        if words & broad:
            return self.list_facts()  # key facts are few: a broad question gets all of them
        return [f for f in self.list_facts()
                if any(w and w in f["text"].lower() for w in words)]

    def list_facts(self) -> list[sqlite3.Row]:
        return self._query("SELECT id, text FROM facts ORDER BY id")

    _NOT_NAMES = {"The", "A", "An", "He", "She", "They", "It", "His", "Her", "Their", "This", "That",
                  "User", "Users", "Jarvis", "I", "When", "If", "And", "But", "Or", "On", "In", "At",
                  "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "AM", "PM"}

    def vocabulary(self, limit: int = 40) -> list[str]:
        """Names Jarvis knows (people, pets, places), to help speech recognition spell them right."""
        import re

        # Trackers and lists first: they're what people name out loud most ("Tiger's medicine").
        text = ""
        for table in ("trackers", "lists"):
            try:
                text += " " + " ".join(r["name"] for r in self._query(f"SELECT name FROM {table}"))
            except sqlite3.OperationalError:  # not set up yet
                pass
        text += " " + " ".join(r["text"] for r in self.list_facts())
        text += " " + " ".join(r["text"] for r in self._query("SELECT text FROM notes ORDER BY id DESC LIMIT 200"))
        seen: dict[str, None] = {}
        for word in re.findall(r"\b[A-Z][a-zA-Z'-]{2,}\b", text):
            word = word.removesuffix("'s")
            if word not in self._NOT_NAMES and word not in seen:
                seen[word] = None
        return list(seen)[:limit]

    def update_fact(self, fact_id: int, text: str) -> bool:
        return self._exec("UPDATE facts SET text=? WHERE id=?", (text.strip(), fact_id)).rowcount > 0

    def update_note(self, note_id: int, text: str) -> bool:
        return self._exec("UPDATE notes SET text=? WHERE id=?", (text.strip(), note_id)).rowcount > 0

    def list_notes(self, limit: int = 200) -> list[sqlite3.Row]:
        return self._query("SELECT id, text, created FROM notes ORDER BY id DESC LIMIT ?", (limit,))

    def remove_fact(self, fact_id: int) -> bool:
        return self._exec("DELETE FROM facts WHERE id=?", (fact_id,)).rowcount > 0

    # --- notes -----------------------------------------------------------
    def add_note(self, text: str) -> int:
        return self._exec(
            "INSERT INTO notes(text, created) VALUES (?, ?)", (text.strip(), now_utc())
        ).lastrowid

    def search_notes(self, query: str, limit: int = 5) -> list[sqlite3.Row]:
        q = _fts_query(query)
        if not q:
            return []
        return self._query(
            """SELECT n.id, n.text, n.created FROM notes_fts f
               JOIN notes n ON n.id = f.rowid
               WHERE notes_fts MATCH ? ORDER BY bm25(notes_fts) LIMIT ?""",
            (q, limit),
        )

    def get_note(self, note_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT id, text, created FROM notes WHERE id=?", (note_id,))
        return rows[0] if rows else None

    def delete_note(self, note_id: int) -> bool:
        return self._exec("DELETE FROM notes WHERE id=?", (note_id,)).rowcount > 0

    # --- conversation log ------------------------------------------------
    def log_heard(self, session: str, text: str, what_happened: str) -> None:
        """Something heard that got no answer, so the chat still shows it: what was heard, and a
        label for what became of it ("Ended the conversation", "Ignored: ...")."""
        if not (text or "").strip():
            return
        self.log(session, "user", text.strip())
        self.log(session, "tool", f"[heard] {what_happened}")

    def log(self, session: str, role: str, content: str) -> None:
        self._exec(
            "INSERT INTO messages(session, role, content, created) VALUES (?, ?, ?, ?)",
            (session, role, content, now_utc()),
        )

    def recent_messages(self, session: str, limit: int, since: str | None = None) -> list[sqlite3.Row]:
        """Most recent user/assistant turns for a session, oldest first (optionally only after `since`)."""
        rows = self._query(
            """SELECT role, content, created FROM messages
               WHERE session=? AND role IN ('user','assistant') AND created >= ?
               ORDER BY id DESC LIMIT ?""",
            (session, since or "", limit),
        )
        return list(reversed(rows))

    def recent_conversation(self, limit: int, since: str, skip_sessions=("selftest", "bench")) -> list[sqlite3.Row]:
        """The latest user/assistant turns from every device, oldest first: one conversation with the user."""
        marks = ",".join("?" * len(skip_sessions))
        rows = self._query(
            f"""SELECT role, content, created FROM messages
               WHERE role IN ('user','assistant') AND created >= ? AND session NOT IN ({marks})
               ORDER BY id DESC LIMIT ?""",
            (since, *skip_sessions, limit),
        )
        return list(reversed(rows))

    def history_page(self, before_id: int | None, limit: int, skip_sessions=("selftest", "bench")) -> list[sqlite3.Row]:
        """User and assistant messages from every conversation, newest first, older than before_id."""
        marks = ",".join("?" * len(skip_sessions))
        return self._query(
            f"""SELECT id, session, role, content, created FROM messages
                WHERE role IN ('user','assistant') AND id < ? AND session NOT IN ({marks})
                ORDER BY id DESC LIMIT ?""",
            (before_id or 2**62, *skip_sessions, limit),
        )

    # --- approvals -------------------------------------------------------
    def create_approval(self, tool: str, args: dict) -> int:
        return self._exec(
            "INSERT INTO approvals(tool, args, status, created) VALUES (?, ?, 'pending', ?)",
            (tool, json.dumps(args), now_utc()),
        ).lastrowid

    def get_approval(self, approval_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM approvals WHERE id=?", (approval_id,))
        return rows[0] if rows else None

    def pending_approvals(self) -> list[sqlite3.Row]:
        return self._query("SELECT * FROM approvals WHERE status='pending' ORDER BY id")

    def set_approval(self, approval_id: int, status: str, result: str | None = None) -> None:
        self._exec(
            "UPDATE approvals SET status=?, result=?, decided=? WHERE id=?",
            (status, result, now_utc(), approval_id),
        )

    # --- reminders -------------------------------------------------------
    def add_reminder(self, due_utc: str, text: str, kind: str = "reminder") -> int:
        return self._exec(
            "INSERT INTO reminders(due_utc, text, status, created, kind) VALUES (?, ?, 'pending', ?, ?)",
            (due_utc, text.strip(), now_utc(), kind),
        ).lastrowid

    def pending_reminders(self, kind: str | None = "reminder") -> list[sqlite3.Row]:
        if kind is None:
            return self._query(
                "SELECT id, due_utc, text, kind FROM reminders WHERE status='pending' ORDER BY due_utc")
        return self._query(
            "SELECT id, due_utc, text, kind FROM reminders WHERE status='pending' AND kind=? ORDER BY due_utc",
            (kind,),
        )

    def due_reminders(self, now_utc_iso: str) -> list[sqlite3.Row]:
        return self._query(
            "SELECT id, due_utc, text, kind FROM reminders WHERE status='pending' AND due_utc<=? ORDER BY due_utc",
            (now_utc_iso,),
        )

    def get_reminder(self, reminder_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT id, due_utc, text, kind, status FROM reminders WHERE id=?", (reminder_id,))
        return rows[0] if rows else None

    def update_reminder(self, reminder_id: int, text: str | None = None, due_utc: str | None = None) -> bool:
        row = self.get_reminder(reminder_id)
        if row is None:
            return False
        self._exec("UPDATE reminders SET text=?, due_utc=? WHERE id=?",
                   ((text or row["text"]).strip(), due_utc or row["due_utc"], reminder_id))
        return True

    def reschedule_reminder(self, reminder_id: int, due_utc: str) -> None:
        self._exec("UPDATE reminders SET due_utc=? WHERE id=?", (due_utc, reminder_id))

    def set_reminder_status(self, reminder_id: int, status: str) -> bool:
        return (
            self._exec("UPDATE reminders SET status=? WHERE id=?", (status, reminder_id)).rowcount
            > 0
        )

    # --- routines (recurring briefings and reminders) ------------------------
    def add_routine(self, kind: str, text: str, time: str, days: str) -> int:
        return self._exec(
            "INSERT INTO routines(kind, text, time, days) VALUES (?, ?, ?, ?)", (kind, text.strip(), time, days)
        ).lastrowid

    def routines(self, enabled_only: bool = False) -> list[sqlite3.Row]:
        sql = "SELECT * FROM routines" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY id"
        return self._query(sql)

    def get_routine(self, routine_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM routines WHERE id=?", (routine_id,))
        return rows[0] if rows else None

    def update_routine(self, routine_id: int, **fields) -> bool:
        allowed = {"text", "time", "days", "skip_dates", "extra_dates", "enabled", "last_run", "skip_holidays"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        cols = ", ".join(f"{k}=?" for k in sets)
        return self._exec(f"UPDATE routines SET {cols} WHERE id=?", (*sets.values(), routine_id)).rowcount > 0

    def delete_routine(self, routine_id: int) -> bool:
        return self._exec("DELETE FROM routines WHERE id=?", (routine_id,)).rowcount > 0

    # --- small settings store (home location, last briefing, held messages) ----
    def get(self, key: str, default: str | None = None) -> str | None:
        rows = self._query("SELECT value FROM kv WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def put(self, key: str, value: str) -> None:
        self._exec("INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, value))

    def hold(self, text: str) -> None:
        """Keep a message for the next briefing (used during quiet hours)."""
        held = json.loads(self.get("held", "[]"))
        held.append(text)
        self.put("held", json.dumps(held))

    def peek_held(self) -> list[str]:
        """What's being held, without clearing it."""
        return json.loads(self.get("held", "[]"))

    def take_held(self) -> list[str]:
        held = json.loads(self.get("held", "[]"))
        self.put("held", "[]")
        return held

    def close(self) -> None:
        with self._lock:
            self._db.close()
