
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

