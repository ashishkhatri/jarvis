"""Promises: things the user says they'll do ("I'll email Julie the quote tomorrow").

They're picked up by the after-exchange pass in notebook.py, so nobody has to ask Jarvis to
track them. Each one is open until it's done or dropped.

When Jarvis brings them up:
- with a time ("by 3 PM"), once at that time;
- with a day only ("tomorrow", "Friday"), in that day's morning briefing;
- with no time at all, in the next morning briefing;
and every briefing after that mentions the ones still open, until they're done or dropped.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .tools import ToolContext

SCHEMA = """
CREATE TABLE IF NOT EXISTS promises (
    id         INTEGER PRIMARY KEY,
    text       TEXT NOT NULL,             -- what the user will do, e.g. "email Julie the quote"
    created    TEXT NOT NULL,
    due_utc    TEXT,                      -- a check-in time, when one was given
    due_day    TEXT,                      -- a day only (YYYY-MM-DD): mention in that day's briefing
    status     TEXT NOT NULL DEFAULT 'open',   -- open | done | dropped
    closed_at  TEXT,
    checked_at TEXT                       -- when Jarvis last asked about it
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_schema(memory) -> None:
    memory._db.executescript(SCHEMA)


def parse_when(when: str | None, tz: ZoneInfo) -> tuple[str | None, str | None]:
    """(due_utc, due_day) from 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM'. Anything else means no due date."""
    when = (when or "").strip()
    if not when:
        return None, None
    try:
        if len(when) == 10:
            return None, date.fromisoformat(when).isoformat()
        dt = datetime.fromisoformat(when)
    except ValueError:
        return None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds"), None


def add(memory, text: str, when: str | None, tz: ZoneInfo) -> int:
    due_utc, due_day = parse_when(when, tz)
    return memory._exec(
        "INSERT INTO promises(text, created, due_utc, due_day) VALUES (?, ?, ?, ?)",
        (text.strip().rstrip("."), _now().isoformat(timespec="seconds"), due_utc, due_day),
    ).lastrowid


def get(memory, pid: int):
    rows = memory._query("SELECT * FROM promises WHERE id=?", (pid,))
    return rows[0] if rows else None


def open_promises(memory) -> list:
    return memory._query(
        "SELECT * FROM promises WHERE status='open' ORDER BY COALESCE(due_utc, due_day || 'T23:59', created), id")


def close(memory, pid: int, status: str = "done") -> bool:
    return memory._exec(
        "UPDATE promises SET status=?, closed_at=? WHERE id=? AND status='open'",
        (status, _now().isoformat(timespec="seconds"), pid)).rowcount > 0


def move(memory, pid: int, when: str | None, tz: ZoneInfo) -> bool:
    due_utc, due_day = parse_when(when, tz)
    return memory._exec(
        "UPDATE promises SET due_utc=?, due_day=?, checked_at=NULL WHERE id=?",
        (due_utc, due_day, pid)).rowcount > 0


def update(memory, pid: int, text: str | None = None, when: str | None = None, tz: ZoneInfo | None = None,
           set_when: bool = False) -> bool:
    if get(memory, pid) is None:
        return False
    if text:
        memory._exec("UPDATE promises SET text=? WHERE id=?", (text.strip().rstrip("."), pid))
    if set_when:
        move(memory, pid, when, tz)
    return True


def delete(memory, pid: int) -> bool:
    return memory._exec("DELETE FROM promises WHERE id=?", (pid,)).rowcount > 0


def when_text(p, tz: ZoneInfo, today: date | None = None) -> str:
    """'by 3 PM today', 'tomorrow', 'on Friday', or '' for no due date."""
    today = today or datetime.now(tz).date()
    if p["due_utc"]:
        dt = datetime.fromisoformat(p["due_utc"]).astimezone(tz)
        clock = dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
        return f"by {clock} {_day_text(dt.date(), today)}"
    if p["due_day"]:
        return _day_text(date.fromisoformat(p["due_day"]), today)
    return ""


def _day_text(d: date, today: date) -> str:
    off = (d - today).days
    if off == 0:
        return "today"
    if off == 1:
        return "tomorrow"
    if off == -1:
        return "yesterday"
    if 1 < off < 7:
        return f"on {d.strftime('%A')}"
    return f"on {d.strftime('%B')} {d.day}"


def summary_lines(memory, tz: ZoneInfo) -> list[str]:
    """One line per open promise, for the model's context and the capture pass."""
    out = []
    for p in open_promises(memory):
        when = when_text(p, tz)
        out.append(f"#{p['id']}: {p['text']}" + (f" ({when})" if when else ""))
    return out


# --- when to bring them up ------------------------------------------------------
def due_checkins(memory, now: datetime | None = None) -> list:
    """Open promises whose check-in time has come and that haven't been asked about since."""
    now = (now or _now()).isoformat(timespec="seconds")
    return memory._query(
        "SELECT * FROM promises WHERE status='open' AND due_utc IS NOT NULL AND due_utc <= ? "
        "AND (checked_at IS NULL OR checked_at < due_utc) ORDER BY due_utc", (now,))


def for_briefing(memory, today: date, tz: ZoneInfo) -> list:
    """Open promises the morning briefing should mention: anything not still in the future."""
    rows = []
    for p in open_promises(memory):
        if p["due_day"] and p["due_day"] > today.isoformat():
            continue  # "on Friday": wait for Friday's briefing
        if p["due_utc"] and not p["checked_at"] and \
                datetime.fromisoformat(p["due_utc"]).astimezone(tz).date() >= today:
            continue  # a timed one today or later: its own check-in comes first
        rows.append(p)
    return rows


def mark_checked(memory, ids: list[int], now: datetime | None = None) -> None:
    stamp = (now or _now()).isoformat(timespec="seconds")
    for pid in ids:
        memory._exec("UPDATE promises SET checked_at=? WHERE id=?", (stamp, pid))


def checkin_text(p, name: str) -> str:
    return f"Pardon me, {name}. You said you'd {p['text']}. Done, or still on your list?"


# --- tools ----------------------------------------------------------------------
def register_promise_tools(registry, memory) -> None:
    ensure_schema(memory)

    @registry.register(
        "add_promise",
        "Track something the user said they'll do, so you can check in later. Usually this happens "
        "automatically; use it only when the user asks you to keep track of something they'll do. "
        "'when' is a local 'YYYY-MM-DD' for a day, 'YYYY-MM-DDTHH:MM' for a time, or empty "
        "(then you ask about it in the next morning briefing).",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What they'll do, starting with a verb: 'email Julie the quote'"},
                "when": {"type": "string", "description": "Local day or time, or empty"},
            },
            "required": ["text"],
        },
    )
    def add_promise(ctx: ToolContext, text: str, when: str = "") -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        pid = add(ctx.memory, text, when, tz)
        w = when_text(get(ctx.memory, pid), tz)
        return f"Tracking promise #{pid}: {text}" + (f" ({w})." if w else " (I'll ask in the morning briefing).")

    @registry.register(
        "update_promise",
        "Change a tracked promise (ids are in the open promises list in your context). "
        "action: 'done' when the user did it, 'drop' when they no longer need to, "
        "'move' to check in at a new 'when' (local 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM'; empty = next briefing), "
        "'edit' to change the text.",
        {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "action": {"type": "string", "enum": ["done", "drop", "move", "edit"]},
                "when": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["id", "action"],
        },
    )
    def update_promise(ctx: ToolContext, id: int, action: str, when: str = "", text: str = "") -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        p = get(ctx.memory, int(id))
        if p is None:
            return f"There's no promise #{id}."
        if action in ("done", "drop"):
            if not close(ctx.memory, p["id"], "done" if action == "done" else "dropped"):
                return f"Promise #{id} was already closed."
            return f"Promise #{id} ({p['text']}) marked {'done' if action == 'done' else 'dropped'}."
        if action == "move":
            move(ctx.memory, p["id"], when, tz)
            w = when_text(get(ctx.memory, p["id"]), tz)
            return f"Promise #{id} moved" + (f" to {w}." if w else " to the next morning briefing.")
        if action == "edit" and text:
            update(ctx.memory, p["id"], text=text)
            return f"Promise #{id} now reads: {text}"
        return "Nothing changed: give a valid action (and text for 'edit')."
