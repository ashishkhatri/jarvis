"""Trackers: "log it when it happens, and tell me when it's due again".

One general rule set covers medication (Cimi's medicine: every 6 hours, at most 4 in any
24 hours, never sooner), chores (AC filter: every 90 days), care (water the plants: every
3 days), habits and anything else with a rhythm.

A tracker has:
- every:      how long after the last time it's due (or allowed) again
- max/per:    optionally, at most N times in any rolling window (e.g. 4 per 24 hours)
- not_before: True for things that must not happen early (medication): logging early warns
- remind:     a reminder is set for when it's next due, replacing the previous one
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS trackers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    every_hours REAL NOT NULL,
    max_count INTEGER,
    per_hours REAL,
    not_before INTEGER NOT NULL DEFAULT 0,
    remind INTEGER NOT NULL DEFAULT 1,
    reminder_id INTEGER,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tracker_events (
    id INTEGER PRIMARY KEY,
    tracker_id INTEGER NOT NULL,
    at_utc TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""

_UNITS = {"m": 1 / 60, "min": 1 / 60, "mins": 1 / 60, "minute": 1 / 60, "minutes": 1 / 60,
          "h": 1, "hr": 1, "hrs": 1, "hour": 1, "hours": 1,
          "d": 24, "day": 24, "days": 24, "w": 168, "wk": 168, "week": 168, "weeks": 168,
          "month": 730, "months": 730, "year": 8760, "years": 8760}


_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
                 "forty-five": 45, "half an": 0.5, "half a": 0.5, "a couple of": 2, "couple of": 2, "a few": 3}


def parse_when(text: str, tz: ZoneInfo) -> datetime:
    """When something happened, in UTC: local 'YYYY-MM-DDTHH:MM', or how long ago ('5 minutes
    ago', 'five minutes ago', 'half an hour ago', '2 hours ago')."""
    t = " ".join(str(text).strip().lower().split())
    m = re.fullmatch(r"(.+?)\s+(min(?:ute)?s?|hours?|hrs?|h|m)\s+ago", t)
    if m:
        n = m.group(1)
        amount = float(n) if re.fullmatch(r"\d+(?:\.\d+)?", n) else _NUMBER_WORDS.get(n)
        if amount is None:
            raise ValueError(f"I can't read {text!r}; give the time as YYYY-MM-DDTHH:MM or '5 minutes ago'.")
        unit = m.group(2)
        return _now() - (timedelta(minutes=amount) if unit.startswith("m") else timedelta(hours=amount))
    local = datetime.fromisoformat(t.upper().replace(" ", "T"))
    return (local if local.tzinfo else local.replace(tzinfo=tz)).astimezone(UTC)


def parse_duration(text) -> float:
    """'6 hours', '90 days', '2 weeks', '1 day', 'day', or a bare number of hours -> hours."""
    if isinstance(text, (int, float)):
        return float(text)
    t = str(text).strip().lower().replace("every", "").replace("a ", "1 ").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)?\s*([a-z]+)?", t)
    if not m or not (m.group(1) or m.group(2)):
        raise ValueError(f"I can't read the duration {text!r}; try '6 hours' or '90 days'.")
    n = float(m.group(1) or 1)
    unit = m.group(2) or "hours"
    if unit not in _UNITS:
        raise ValueError(f"Unknown unit {unit!r} in {text!r}.")
    return n * _UNITS[unit]


def _fmt_hours(h: float) -> str:
    for unit, size in (("week", 168), ("day", 24), ("hour", 1)):
        if h >= size and abs(h / size - round(h / size)) < 1e-9:
            n = round(h / size)
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{h * 60:g} minutes" if h < 1 else f"{h:g} hours"


def ensure_schema(memory) -> None:
    with memory._lock:
        memory._db.executescript(SCHEMA)
        cols = [r[1] for r in memory._db.execute("PRAGMA table_info(trackers)")]
        if "next_override" not in cols:  # set_next_due: the user's own "next one is at..." (UTC)
            memory._db.execute("ALTER TABLE trackers ADD COLUMN next_override TEXT")
        # Was "...: the next one is allowed now", which reads wrongly in a list ("allowed now at 12:47 AM").
        memory._db.execute("UPDATE events SET title=substr(title, 1, length(title) - 4) "
                           "WHERE kind='reminder' AND title LIKE '%: the next one is allowed now'")
        memory._db.commit()
    _migrate_medications(memory)


def _migrate_medications(memory) -> None:
    """The first version tracked only medication; carry those over once."""
    has = memory._query("SELECT name FROM sqlite_master WHERE type='table' AND name='medications'")
    if not has or memory._query("SELECT 1 FROM trackers LIMIT 1"):
        return
    for med in memory._query("SELECT * FROM medications ORDER BY id"):
        tid = memory._exec(
            "INSERT INTO trackers(name, every_hours, max_count, per_hours, not_before, remind, reminder_id, created)"
            " VALUES (?,?,?,?,1,?,?,?)",
            (med["name"], med["every_hours"], med["max_per_day"], 24 if med["max_per_day"] else None,
             med["remind"], med["reminder_id"], med["created"])).lastrowid
        for d in memory._query("SELECT given_utc FROM doses WHERE med_id=? ORDER BY given_utc", (med["id"],)):
            memory._exec("INSERT INTO tracker_events(tracker_id, at_utc) VALUES (?, ?)", (tid, d["given_utc"]))


def _now() -> datetime:
    return datetime.now(UTC)


def all_trackers(memory):
    return memory._query("SELECT * FROM trackers ORDER BY id")


def sounds_like(name: str) -> str:
    """A key that's the same for names that sound the same but are spelled differently, as speech
    to text spells them: Cimi / Simi / Kimi, Cathy / Kathy, Zoe / Zoey, Phil / Fil."""
    s = re.sub(r"'s\b", "", name.lower())
    s = re.sub(r"[^a-z0-9 ]", "", s)
    s = s.replace("ph", "f").replace("ck", "k").replace("k", "c").replace("z", "s").replace("y", "i")
    s = re.sub(r"c(?=[eis])", "s", s)
    s = re.sub(r"(.)\1+", r"\1", s)                 # doubled letters
    return " ".join(s.split())


def find_tracker(memory, name: str):
    rows = all_trackers(memory)
    low = name.strip().lower()
    for r in rows:
        if r["name"].lower() == low:
            return r
    alike = [r for r in rows if sounds_like(r["name"]) == sounds_like(name)]
    if len(alike) == 1:                              # "Simi's medicine" is "Cimi's medicine"
        return alike[0]
    filler = {"the", "my", "her", "his", "a", "an", "dose", "doses", "medicine", "medication", "meds"}
    words = [w for w in re.findall(r"[a-z0-9]+", low.replace("'s", "")) if w not in filler and len(w) > 1]
    hits = [r for r in rows if words and all(w in r["name"].lower() for w in words)]
    if not hits and words:  # "medicine" alone etc.
        hits = [r for r in rows if any(w in r["name"].lower() for w in words)]
    return hits[0] if len(hits) == 1 else None


def events(memory, tracker, within_hours: float | None = None) -> list[datetime]:
    if within_hours is None:
        within_hours = max(48.0, tracker["every_hours"] * 2, tracker["per_hours"] or 0)
    since = (_now() - timedelta(hours=within_hours)).isoformat(timespec="seconds")
    return [datetime.fromisoformat(r["at_utc"]) for r in memory._query(
        "SELECT at_utc FROM tracker_events WHERE tracker_id=? AND at_utc>=? ORDER BY at_utc",
        (tracker["id"], since))]


def last_event(memory, tracker) -> datetime | None:
    rows = memory._query("SELECT at_utc FROM tracker_events WHERE tracker_id=? ORDER BY at_utc DESC LIMIT 1",
                         (tracker["id"],))
    return datetime.fromisoformat(rows[0]["at_utc"]) if rows else None


def _override(tracker) -> datetime | None:
    if "next_override" in tracker.keys() and tracker["next_override"]:
        return datetime.fromisoformat(tracker["next_override"])
    return None


def next_due(tracker, times: list[datetime], last: datetime | None = None) -> datetime | None:
    """When it's next due/allowed, from past times (UTC, sorted). A time the user set with
    set_next_due wins until the next one is logged."""
    last = times[-1] if times else last
    override = _override(tracker)
    if override and (last is None or override > last):
        return override
    if last is None:
        return None
    nxt = last + timedelta(hours=tracker["every_hours"])
    cap, per = tracker["max_count"], tracker["per_hours"]
    if cap and per:
        window = [t for t in times if t > nxt - timedelta(hours=per)]
        while len(window) >= cap:  # the oldest in the window has to age out first
            nxt = window[0] + timedelta(hours=per)
            window = [t for t in times if t > nxt - timedelta(hours=per)]
    return nxt


def _clock(dt: datetime, tz: ZoneInfo) -> str:
    local, today = dt.astimezone(tz), _now().astimezone(tz).date()
    days = (local.date() - today).days
    time = local.strftime("%I:%M %p").lstrip("0")
    if days == 0:
        return time
    if days == 1:
        return f"{time} tomorrow"
    if days == -1:
        return f"{time} yesterday"
    return local.strftime("%a %d %b ") + time if abs(days) < 300 else local.strftime("%d %b %Y")


def _span(delta: timedelta) -> str:
    """'2 hours 35 minutes', '9 hours', '40 minutes': worked out here so nobody does the sums."""
    mins = max(0, round(abs(delta.total_seconds()) / 60))
    days, rest = divmod(mins, 1440)
    hours, mins = divmod(rest, 60)
    parts = [f"{n} {unit}{'s' if n != 1 else ''}" for n, unit in ((days, "day"), (hours, "hour"), (mins, "minute")) if n]
    return " ".join(parts[:2]) or "less than a minute"


def _when(dt: datetime, tz: ZoneInfo) -> str:
    """'1:30 PM tomorrow (in 14 hours 34 minutes)' or '1:30 PM (9 hours 24 minutes ago)'."""
    delta = dt - _now()
    rel = f"in {_span(delta)}" if delta.total_seconds() > 0 else f"{_span(delta)} ago"
    return f"{_clock(dt, tz)} ({rel})"


def _capped(tracker, times: list[datetime], last: datetime | None) -> datetime | None:
    """If the 'at most N per window' limit pushes the next one later than 'every' alone would,
    the time 'every' alone gives (so the reply can say why)."""
    if _override(tracker) or not (tracker["max_count"] and tracker["per_hours"]):
        return None
    last = times[-1] if times else last
    if last is None:
        return None
    plain = last + timedelta(hours=tracker["every_hours"])
    return plain if next_due(tracker, times, last) > plain + timedelta(minutes=1) else None


def _per(h: float) -> str:
    text = _fmt_hours(h)
    return text[2:] if text.startswith("1 ") else text  # "per day", not "per 1 day"


def rule_text(t) -> str:
    rule = f"every {_fmt_hours(t['every_hours'])}"
    if t["max_count"] and t["per_hours"]:
        rule += f", at most {t['max_count']} per {_per(t['per_hours'])}"
    if t["not_before"]:
        rule += ", never early"
    return rule


def status_text(memory, t, tz: ZoneInfo) -> str:
    times = events(memory, t)
    last = times[-1] if times else last_event(memory, t)
    head = f"{t['name']} ({rule_text(t)})"
    if last is None:
        return f"{head}: never logged"
    parts = [f"last {_when(last, tz)}"]
    if t["max_count"] and t["per_hours"]:
        n = len([x for x in times if x > _now() - timedelta(hours=t["per_hours"])])
        parts.append(f"{n} in the last {_fmt_hours(t['per_hours']).replace('1 day', '24 hours')}")
    nxt = next_due(t, times, last)
    word = "allowed" if t["not_before"] else "due"
    if nxt <= _now():
        parts.append(f"next {word} now" if t["not_before"] else f"overdue since {_when(nxt, tz)}")
    else:
        parts.append(f"next {word} {_when(nxt, tz)}")
        if _override(t):
            parts.append("a time the user set")
        plain = _capped(t, times, last)
        if plain:
            parts.append(f"that's the at-most-{t['max_count']}-per-{_per(t['per_hours'])} limit; "
                         f"every {_fmt_hours(t['every_hours'])} alone would make it {_clock(plain, tz)}")
    return f"{head}: " + "; ".join(parts)


def all_status(memory, tz: ZoneInfo) -> str:
    return "\n".join(f"- #{t['id']} {status_text(memory, t, tz)}" for t in all_trackers(memory))


def _reschedule(memory, t) -> int | None:
    if t["reminder_id"]:
        memory.set_reminder_status(t["reminder_id"], "cancelled")
    reminder_id = None
    nxt = next_due(t, events(memory, t), last_event(memory, t))
    if t["remind"] and nxt and nxt > _now():
        text = f"{t['name']}: the next one is allowed" if t["not_before"] else f"{t['name']} is due"
        reminder_id = memory.add_reminder(nxt.isoformat(timespec="seconds"), text)
    memory._exec("UPDATE trackers SET reminder_id=? WHERE id=?", (reminder_id, t["id"]))
    return reminder_id


def record(memory, t, at: datetime | None = None, note: str = "") -> datetime | None:
    """Log one occurrence and reset the reminder. Returns when it was allowed, if this was early."""
    at = at or _now()
    allowed = next_due(t, [x for x in events(memory, t) if x < at])
    memory._exec("INSERT INTO tracker_events(tracker_id, at_utc, note) VALUES (?, ?, ?)",
                 (t["id"], at.isoformat(timespec="seconds"), note or ""))
    memory._exec("UPDATE trackers SET next_override=NULL WHERE id=?", (t["id"],))   # logged: rules apply again
    t = memory._query("SELECT * FROM trackers WHERE id=?", (t["id"],))[0]
    _reschedule(memory, t)
    early = t["not_before"] and allowed and at < allowed - timedelta(minutes=5)
    return allowed if early else None


def spoken_status(memory, t, tz: ZoneInfo) -> str:
    """The status as a sentence to say out loud."""
    times = events(memory, t)
    last = times[-1] if times else last_event(memory, t)
    if last is None:
        return f"{t['name']} hasn't been logged yet."
    out = f"{t['name']} was last logged at {_clock(last, tz)}."
    if t["max_count"] and t["per_hours"]:
        n = len([x for x in times if x > _now() - timedelta(hours=t["per_hours"])])
        window = _fmt_hours(t["per_hours"]).replace("1 day", "24 hours")
        out += f" That's {n} in the last {window}."
    nxt = next_due(t, times, last)
    if nxt <= _now():
        out += " The next one is allowed now." if t["not_before"] else f" It's been due since {_clock(nxt, tz)}."
    else:
        out += f" The next one is {'allowed' if t['not_before'] else 'due'} at {_clock(nxt, tz)}."
    return out


def register_tracker_tools(registry, memory) -> None:
    ensure_schema(memory)

    def tz_of(ctx):
        return ZoneInfo(ctx.settings.timezone)

    def reload(t):
        return memory._query("SELECT * FROM trackers WHERE id=?", (t["id"],))[0]

    @registry.register(
        "setup_tracker",
        "Track something that happens on a rhythm: medication (people or pets), chores, care, habits. "
        "'every' is how long after the last time it's due again ('6 hours', '90 days', '1 week'). "
        "Optionally 'max' times 'per' window ('4' per '24 hours'). Set not_before=true for anything "
        "that must not happen early, such as medication. Changing an existing tracker's rules is fine.",
        {"type": "object", "properties": {
            "name": {"type": "string", "description": "e.g. \"Cimi's medicine\", \"AC filter\", \"Water the plants\""},
            "every": {"type": "string"},
            "max": {"type": "integer"},
            "per": {"type": "string", "description": "Window for max, default '24 hours'"},
            "not_before": {"type": "boolean"},
            "remind": {"type": "boolean", "description": "Remind when due (default true)"},
        }, "required": ["name", "every"]},
    )
    def setup_tracker(ctx, name: str, every: str, max: int | None = None, per: str | None = None,
                      not_before: bool = False, remind: bool = True) -> str:
        every_h = parse_duration(every)
        per_h = parse_duration(per or "24 hours") if max else None
        existing = find_tracker(memory, name)
        same = existing and (existing["name"].lower() == name.strip().lower()
                             or sounds_like(existing["name"]) == sounds_like(name))
        if same:   # the same thing, even if it was heard with another spelling: never a second tracker
            memory._exec("UPDATE trackers SET every_hours=?, max_count=?, per_hours=?, not_before=?, remind=? "
                         "WHERE id=?", (every_h, max, per_h, int(not_before), int(remind), existing["id"]))
            t = reload(existing)
            _reschedule(memory, t)
            also = "" if existing["name"].lower() == name.strip().lower() else \
                f" (that's {existing['name']}: {name.strip()} sounds the same, so no second tracker)"
            return f"Updated{also}. " + status_text(memory, reload(t), tz_of(ctx))
        tid = memory._exec(
            "INSERT INTO trackers(name, every_hours, max_count, per_hours, not_before, remind, created)"
            " VALUES (?,?,?,?,?,?,?)",
            (name.strip(), every_h, max, per_h, int(not_before), int(remind),
             _now().isoformat(timespec="seconds"))).lastrowid
        t = memory._query("SELECT * FROM trackers WHERE id=?", (tid,))[0]
        return f"Tracking {t['name']}: {rule_text(t)}. Log it with log_event each time it happens."

    @registry.register(
        "log_event",
        "Record that a tracked thing just happened (or at 'when'): a dose given, the filter changed, "
        "the plants watered. Sets the reminder for when it's next due. Use it whenever the user says so.",
        {"type": "object", "properties": {
            "tracker": {"type": "string"},
            "when": {"type": "string", "description": "When it happened, if not just now: how long ago as "
                     "the user said it ('5 minutes ago', 'half an hour ago') or local time YYYY-MM-DDTHH:MM"},
            "note": {"type": "string", "description": "Optional detail, e.g. 'half dose'"},
        }, "required": ["tracker"]},
    )
    def log_event(ctx, tracker: str, when: str | None = None, note: str = "") -> str:
        t = find_tracker(memory, tracker)
        if t is None:
            names = ", ".join(r["name"] for r in all_trackers(memory)) or "none yet"
            return f"No tracker matches {tracker!r} (trackers: {names}). Set one up with setup_tracker."
        tz = tz_of(ctx)
        at = _now()
        if when:
            try:
                at = parse_when(when, tz)
            except ValueError as exc:
                return f"Not logged: {exc}"
        allowed = record(memory, t, at, note)
        out = (f"Logged at {_clock(at, tz)}. " if when else "Logged. ") + status_text(memory, reload(t), tz)
        if allowed:
            out += (f". WARNING: that was early: it wasn't allowed until {_clock(allowed, tz)}, "
                    f"{_span(allowed - at)} after when it was given. Tell the user, using these times as written.")
        return out

    @registry.register(
        "set_next_due",
        "Set when a tracked thing is next due or allowed, when the user says so (\"Tiger's next dose "
        "should be at 10:55 AM\"). Holds until it's next logged, then the tracker's rules apply again. "
        "Use this for corrections; don't set a separate reminder or change routines for a tracker.",
        {"type": "object", "properties": {
            "tracker": {"type": "string"},
            "when": {"type": "string", "description": "Local time YYYY-MM-DDTHH:MM"},
        }, "required": ["tracker", "when"]},
    )
    def set_next_due(ctx, tracker: str, when: str) -> str:
        t = find_tracker(memory, tracker)
        if t is None:
            names = ", ".join(r["name"] for r in all_trackers(memory)) or "none yet"
            return f"No tracker matches {tracker!r} (trackers: {names})."
        tz = tz_of(ctx)
        local = datetime.fromisoformat(when.strip().replace(" ", "T"))
        at = (local if local.tzinfo else local.replace(tzinfo=tz)).astimezone(UTC)
        memory._exec("UPDATE trackers SET next_override=? WHERE id=?", (at.isoformat(timespec="seconds"), t["id"]))
        _reschedule(memory, reload(t))
        return "Set. " + status_text(memory, reload(t), tz)

    @registry.register(
        "tracker_status",
        "When a tracked thing last happened, how many times recently, and when it's next due or allowed. "
        "Without a name, all trackers.",
        {"type": "object", "properties": {"tracker": {"type": "string"}}},
    )
    def tracker_status(ctx, tracker: str | None = None) -> str:
        tz = tz_of(ctx)
        if tracker:
            t = find_tracker(memory, tracker)
            return status_text(memory, t, tz) if t else f"No tracker matches {tracker!r}."
        return all_status(memory, tz) or "Nothing is being tracked."

    @registry.register(
        "undo_last_event",
        "Remove the most recent log entry of a tracker (logged by mistake).",
        {"type": "object", "properties": {"tracker": {"type": "string"}}, "required": ["tracker"]},
    )
    def undo_last_event(ctx, tracker: str) -> str:
        t = find_tracker(memory, tracker)
        if t is None:
            return f"No tracker matches {tracker!r}."
        rows = memory._query("SELECT id FROM tracker_events WHERE tracker_id=? ORDER BY at_utc DESC LIMIT 1",
                             (t["id"],))
        if not rows:
            return "Nothing to undo."
        memory._exec("DELETE FROM tracker_events WHERE id=?", (rows[0]["id"],))
        _reschedule(memory, reload(t))
        return "Removed the last entry. " + status_text(memory, reload(t), tz_of(ctx))

    @registry.register(
        "merge_trackers",
        "Two trackers that are really the same thing (e.g. the same pet's medicine under two spellings): "
        "move everything logged on 'duplicate' to 'keep', and remove 'duplicate'.",
        {"type": "object", "properties": {
            "keep": {"type": "string", "description": "The tracker to keep, by its exact name"},
            "duplicate": {"type": "string", "description": "The one to fold into it and remove, by its exact name"},
        }, "required": ["keep", "duplicate"]},
    )
    def merge_trackers(ctx, keep: str, duplicate: str) -> str:
        rows = all_trackers(memory)
        exact = {r["name"].lower(): r for r in rows}
        k = exact.get(keep.strip().lower()) or find_tracker(memory, keep)
        d = exact.get(duplicate.strip().lower()) or find_tracker(memory, duplicate)
        if k is None or d is None:
            missing = keep if k is None else duplicate
            return f"No tracker matches {missing!r}. Trackers: " + ", ".join(r["name"] for r in rows)
        if k["id"] == d["id"]:
            return f"Those are both {k['name']}: nothing to merge."
        moved = len(memory._query("SELECT id FROM tracker_events WHERE tracker_id=?", (d["id"],)))
        memory._exec("UPDATE tracker_events SET tracker_id=? WHERE tracker_id=?", (k["id"], d["id"]))
        if d["reminder_id"]:
            memory.set_reminder_status(d["reminder_id"], "cancelled")
        memory._exec("DELETE FROM trackers WHERE id=?", (d["id"],))
        t = reload(k)
        _reschedule(memory, t)
        return (f"Merged {d['name']} into {k['name']} ({moved} logged time{'s' if moved != 1 else ''} moved) "
                f"and removed {d['name']}. " + status_text(memory, reload(t), tz_of(ctx)))

    @registry.register(
        "delete_tracker",
        "Stop tracking something, removing its history.",
        {"type": "object", "properties": {"tracker": {"type": "string"}}, "required": ["tracker"]},
    )
    def delete_tracker(ctx, tracker: str) -> str:
        t = find_tracker(memory, tracker)
        if t is None:
            return f"No tracker matches {tracker!r}."
        if t["reminder_id"]:
            memory.set_reminder_status(t["reminder_id"], "cancelled")
        memory._exec("DELETE FROM tracker_events WHERE tracker_id=?", (t["id"],))
        memory._exec("DELETE FROM trackers WHERE id=?", (t["id"],))
        return f"Stopped tracking {t['name']}."
