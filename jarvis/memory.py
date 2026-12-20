"""Jarvis's long-term memory, in one SQLite file.

Tables
- facts:     short, lasting facts about the user. Always included in the prompt.
- notes:     anything else worth keeping. Searched on demand (full-text search).
- messages:  the conversation log, including tool calls, for context and debugging.
- approvals: actions waiting for the user's OK.
- events:    the calendar: everything on a schedule (events, reminders, the briefing, time off;
             see events.py), in calendars (`calendars`), with what happened to each
             occurrence in `occurrence_log`.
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
    created TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT ''   -- whose: '' = the owner's, else the person's name (people.py)
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT ''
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
    created TEXT NOT NULL,
    person TEXT NOT NULL DEFAULT ''   -- who was talking: '' = the owner, else their name (people.py)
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
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    start TEXT NOT NULL,          -- local wall time in `tz`: YYYY-MM-DDTHH:MM, or YYYY-MM-DD if all day
    end TEXT NOT NULL,            -- same format; for all-day events the day AFTER the last day
    all_day INTEGER NOT NULL DEFAULT 0,
    tz TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    rrule TEXT,                   -- iCalendar RRULE (without "RRULE:") for repeating entries
    exdates TEXT NOT NULL DEFAULT '[]',  -- skipped occurrences (their local start)
    alert_minutes INTEGER,        -- spoken heads-up this many minutes before; NULL = default
    first_utc TEXT NOT NULL,      -- start of the first occurrence (UTC), for range queries
    last_utc TEXT,                -- end of the last occurrence (UTC); NULL = repeats forever
    calendar TEXT NOT NULL DEFAULT 'Ashish',
    uid TEXT,                     -- iCalendar UID, so a re-import updates instead of duplicating
    created TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'event',   -- event | reminder | followup | briefing | time_off
    rdates TEXT NOT NULL DEFAULT '[]',    -- added occurrences (their local start)
    skip_holidays INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS events_range ON events(first_utc, last_utc);
CREATE TABLE IF NOT EXISTS calendars (
    name TEXT PRIMARY KEY,
    pauses_for_time_off INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT ''   -- '' = the owner's, 'shared' = everyone's, else a person's name
);
CREATE TABLE IF NOT EXISTS people (
    name TEXT PRIMARY KEY,
    address TEXT NOT NULL DEFAULT '',   -- how Jarvis addresses them ("ma'am"); '' = the owner's setting
    calendar TEXT NOT NULL,
    owner INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS voice_samples (
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    vec BLOB NOT NULL,                  -- float32 speaker embedding, unit length (voices.py)
    seconds REAL NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS occurrence_log (
    event_id INTEGER NOT NULL,
    occurrence TEXT NOT NULL,     -- the occurrence's local start, minutes (Occurrence.key)
    what TEXT NOT NULL,           -- done | missed | alert
    at TEXT NOT NULL,
    PRIMARY KEY (event_id, occurrence, what)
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
    def __init__(self, path: Path | str, tz: str = "UTC"):
        self.path = Path(path)
        self.tz = tz   # the user's time zone: one-off reminders are stored in it
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(events)")}
        if cols and "kind" not in cols:   # a calendar from before everything moved into it
            for col, decl in (("kind", "TEXT NOT NULL DEFAULT 'event'"), ("rdates", "TEXT NOT NULL DEFAULT '[]'"),
                              ("skip_holidays", "INTEGER NOT NULL DEFAULT 0"), ("enabled", "INTEGER NOT NULL DEFAULT 1")):
                self._db.execute(f"ALTER TABLE events ADD COLUMN {col} {decl}")
        have = {r[1] for r in self._db.execute("PRAGMA table_info(messages)")}
        if have and "person" not in have:
            self._db.execute("ALTER TABLE messages ADD COLUMN person TEXT NOT NULL DEFAULT ''")
        for table in ("facts", "notes", "calendars"):   # whose (people.py), for databases from before
            have = {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}
            if have and "owner" not in have:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
                if table == "calendars":
                    self._db.execute("UPDATE calendars SET owner='shared' WHERE name='Household'")
        self._db.executescript(SCHEMA)
        for name, pauses, owner in (("Ashish", 0, ""), ("Work", 1, ""), ("Household", 0, "shared")):
            self._db.execute("INSERT OR IGNORE INTO calendars(name, pauses_for_time_off, owner) VALUES (?, ?, ?)",
                             (name, pauses, owner))
        self._db.commit()
        from .calendar_move import move_into_calendar

        move_into_calendar(self)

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
        """Save a key fact, as the speaker's (people.py); an older version of the same fact of
        theirs is replaced, not duplicated."""
        from .people import memory_owner

        text, owner = text.strip(), memory_owner()
        for row in self._query("SELECT id, text FROM facts WHERE owner=? ORDER BY id", (owner,)):
            if self._same_fact(row["text"], text):
                self._exec("UPDATE facts SET text=?, created=? WHERE id=?", (text, now_utc(), row["id"]))
                return row["id"]
        return self._exec("INSERT INTO facts(text, created, owner) VALUES (?, ?, ?)", (text, now_utc(), owner)).lastrowid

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

    def _whose(self, alias: str = "") -> tuple[str, tuple]:
        """SQL limiting facts or notes to those the person speaking may use (people.py)."""
        from .people import visible_owners

        owners = visible_owners()
        if owners is None:
            return "", ()
        col = f"{alias}.owner" if alias else "owner"
        return f" AND {col} IN ({','.join('?' * len(owners))})", owners

    def list_facts(self) -> list[sqlite3.Row]:
        where, params = self._whose()
        return self._query("SELECT id, text, owner FROM facts WHERE 1=1" + where + " ORDER BY id", params)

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
        where, params = self._whose()
        return self._query("SELECT id, text, created, owner FROM notes WHERE 1=1" + where
                           + " ORDER BY id DESC LIMIT ?", params + (limit,))

    def remove_fact(self, fact_id: int) -> bool:
        return self._exec("DELETE FROM facts WHERE id=?", (fact_id,)).rowcount > 0

    # --- notes -----------------------------------------------------------
    def add_note(self, text: str) -> int:
        from .people import memory_owner

        return self._exec(
            "INSERT INTO notes(text, created, owner) VALUES (?, ?, ?)", (text.strip(), now_utc(), memory_owner())
        ).lastrowid

    def search_notes(self, query: str, limit: int = 5) -> list[sqlite3.Row]:
        q = _fts_query(query)
        if not q:
            return []
        where, params = self._whose("n")
        return self._query(
            """SELECT n.id, n.text, n.created FROM notes_fts f
               JOIN notes n ON n.id = f.rowid
               WHERE notes_fts MATCH ?""" + where + " ORDER BY bm25(notes_fts) LIMIT ?",
            (q,) + params + (limit,),
        )

    def get_note(self, note_id: int) -> sqlite3.Row | None:
        where, params = self._whose()
        rows = self._query("SELECT id, text, created FROM notes WHERE id=?" + where, (note_id,) + params)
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
        from .people import memory_owner

        self._exec(
            "INSERT INTO messages(session, role, content, created, person) VALUES (?, ?, ?, ?, ?)",
            (session, role, content, now_utc(), memory_owner()),
        )

    def _theirs(self) -> tuple[str, tuple]:
        """SQL keeping a conversation to the person talking now (each has their own thread)."""
        from .people import current, memory_owner

        return ("", ()) if current() is None else (" AND person=?", (memory_owner(),))

    def recent_messages(self, session: str, limit: int, since: str | None = None) -> list[sqlite3.Row]:
        """Most recent user/assistant turns for a session, oldest first (optionally only after `since`)."""
        where, params = self._theirs()
        rows = self._query(
            """SELECT role, content, created FROM messages
               WHERE session=? AND role IN ('user','assistant') AND created >= ?""" + where
            + " ORDER BY id DESC LIMIT ?",
            (session, since or "") + params + (limit,),
        )
        return list(reversed(rows))

    def recent_conversation(self, limit: int, since: str, skip_sessions=("selftest", "bench")) -> list[sqlite3.Row]:
        """The latest user/assistant turns from every device, oldest first: one conversation with
        whoever is talking (each person has their own, people.py)."""
        marks = ",".join("?" * len(skip_sessions))
        where, params = self._theirs()
        rows = self._query(
            f"""SELECT role, content, created FROM messages
               WHERE role IN ('user','assistant') AND created >= ? AND session NOT IN ({marks})""" + where
            + " ORDER BY id DESC LIMIT ?",
            (since, *skip_sessions) + params + (limit,),
        )
        return list(reversed(rows))

    def history_page(self, before_id: int | None, limit: int, skip_sessions=("selftest", "bench")) -> list[sqlite3.Row]:
        """User and assistant messages from every conversation, newest first, older than before_id."""
        marks = ",".join("?" * len(skip_sessions))
        return self._query(
            f"""SELECT id, session, role, content, created, person FROM messages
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

    # --- one-off reminders and follow-ups (entries in the calendar) ---------------
    # Trackers, quick commands and follow-ups set reminders through these. They live in the one
    # calendar (`events`, kind reminder/followup); `due_utc` is the time in UTC.
    def _one_offs(self, where: str = "", params: tuple = ()) -> list[dict]:
        rows = self._query(
            "SELECT e.id, e.first_utc AS due_utc, e.title AS text, e.kind, e.calendar FROM events e "
            "WHERE e.kind IN ('reminder','followup') AND e.rrule IS NULL AND e.rdates='[]' AND e.enabled=1 "
            "AND NOT EXISTS (SELECT 1 FROM occurrence_log l WHERE l.event_id=e.id AND l.what IN ('done','missed'))"
            + where + " ORDER BY e.first_utc", params)
        return [dict(r) for r in rows]

    def add_reminder(self, due_utc: str, text: str, kind: str = "reminder", calendar: str | None = None) -> int:
        """A one-off reminder (or follow-up), on the speaker's calendar unless another is given."""
        from zoneinfo import ZoneInfo

        from .events import calendar_named, save_event

        calendar = calendar_named(self, calendar)

        local = datetime.fromisoformat(due_utc).astimezone(ZoneInfo(self.tz)).replace(tzinfo=None, second=0,
                                                                                      microsecond=0)
        return save_event(self, title=text.strip(), start=local, end=local, all_day=False, tz=self.tz,
                          kind=kind, calendar=calendar)

    def pending_reminders(self, kind: str | None = "reminder") -> list[dict]:
        if kind is None:
            return self._one_offs()
        return self._one_offs(" AND e.kind=?", (kind,))

    def due_reminders(self, now_utc_iso: str) -> list[dict]:
        now = datetime.fromisoformat(now_utc_iso).astimezone(timezone.utc).isoformat(timespec="minutes")
        return self._one_offs(" AND e.first_utc<=?", (now,))

    def get_reminder(self, reminder_id: int) -> dict | None:
        rows = self._query("SELECT id, first_utc AS due_utc, title AS text, kind FROM events "
                           "WHERE id=? AND kind IN ('reminder','followup')", (reminder_id,))
        if not rows:
            return None
        log = self._query("SELECT what FROM occurrence_log WHERE event_id=? AND what IN ('done','missed')",
                          (reminder_id,))
        status = {"done": "delivered", "missed": "missed"}[log[0]["what"]] if log else "pending"
        return {**dict(rows[0]), "status": status}

    def update_reminder(self, reminder_id: int, text: str | None = None, due_utc: str | None = None) -> bool:
        from zoneinfo import ZoneInfo

        from .events import get_event, resave

        row = get_event(self, reminder_id)
        if row is None or row["kind"] not in ("reminder", "followup"):
            return False
        changes = {}
        if text:
            changes["title"] = text.strip()
        if due_utc:
            local = datetime.fromisoformat(due_utc).astimezone(ZoneInfo(row["tz"])).replace(tzinfo=None,
                                                                                         second=0, microsecond=0)
            changes.update(start=local, end=local)
        resave(self, row, **changes)
        return True

    def reschedule_reminder(self, reminder_id: int, due_utc: str) -> None:
        self.update_reminder(reminder_id, due_utc=due_utc)

    def set_reminder_status(self, reminder_id: int, status: str) -> bool:
        """delivered / missed: logged against the occurrence; cancelled: removed."""
        from .events import delete_event, get_event, log_occurrence

        row = get_event(self, reminder_id)
        if row is None or row["kind"] not in ("reminder", "followup"):
            return False
        if status == "cancelled":
            delete_event(self, reminder_id)
            return True
        from zoneinfo import ZoneInfo

        key = datetime.fromisoformat(row["start"]).replace(tzinfo=ZoneInfo(row["tz"])) \
            .astimezone(ZoneInfo(self.tz)).isoformat(timespec="minutes")
        log_occurrence(self, reminder_id, key, {"delivered": "done", "missed": "missed"}[status])
        return True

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
