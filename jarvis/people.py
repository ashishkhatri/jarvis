"""Who is talking, for the turn in progress, and what that changes.

Jarvis has one owner (the person the default calendar is named after) and can learn the voices
of others in the household (see voices.py). For each turn the speaker is set here, and:

- how Jarvis addresses them: the owner by JARVIS_USER_NAME ("sir"), others as they asked
  ("ma'am"), a voice he doesn't know as the owner's setting;
- whose memory is used: what someone else tells him is kept as theirs (`owner` on facts and
  notes); the owner sees only his own, others see theirs and the owner's;
- which calendar new entries go on, and which calendars their agenda shows (their own and any
  shared one, like Household);
- a voice he doesn't recognise can't do anything that needs approval.

Outside a turn (the web app, scheduled jobs) nobody is speaking: nothing is filtered.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

SHARED = "shared"   # a calendar's owner when it belongs to everyone (Household)


@dataclass(frozen=True)
class Person:
    name: str
    address: str            # how Jarvis addresses them; "" = the owner's setting
    calendar: str
    owner: bool = False
    known: bool = True      # False: a voice Jarvis doesn't recognise


CURRENT: ContextVar[Person | None] = ContextVar("speaker", default=None)
AUDIO: ContextVar[object | None] = ContextVar("speaker_audio", default=None)   # this turn's audio (int16, 16 kHz)


def current() -> Person | None:
    return CURRENT.get()


def address(settings) -> str:
    """How to address whoever is talking now ("sir", "ma'am")."""
    p = current()
    if p is None or p.owner or not p.known or not p.address:
        return settings.user_name
    return p.address


def memory_owner() -> str:
    """The owner tag for something saved now: '' for the owner (and outside a turn), else their name."""
    p = current()
    return "" if p is None or p.owner or not p.known else p.name


def visible_owners() -> tuple[str, ...] | None:
    """Whose facts and notes this turn may use (None: everyone's, outside a turn)."""
    p = current()
    if p is None:
        return None
    if p.owner or not p.known:
        return ("",)
    return ("", p.name)


def owner_person(memory) -> Person:
    from .events import DEFAULT_CALENDAR

    rows = memory._query("SELECT * FROM people WHERE owner=1")
    name = rows[0]["name"] if rows else DEFAULT_CALENDAR
    return Person(name=name, address="", calendar=DEFAULT_CALENDAR, owner=True)


def unknown_person(memory) -> Person:
    from .events import DEFAULT_CALENDAR

    return Person(name="someone", address="", calendar=DEFAULT_CALENDAR, owner=False, known=False)


def person_named(memory, name: str) -> Person | None:
    rows = memory._query("SELECT * FROM people WHERE lower(name)=lower(?)", (name.strip(),))
    if not rows:
        return None
    r = rows[0]
    return Person(name=r["name"], address=r["address"], calendar=r["calendar"], owner=bool(r["owner"]))


def save_person(memory, name: str, address: str = "") -> Person:
    """Add or update someone Jarvis knows. The owner is the person the default calendar is named
    after; anyone else gets a calendar of their own."""
    from .events import DEFAULT_CALENDAR, add_calendar

    name = " ".join(name.split()).title()
    owner = name.lower() == DEFAULT_CALENDAR.lower()
    calendar = DEFAULT_CALENDAR if owner else name
    if not owner:
        add_calendar(memory, calendar)
        memory._exec("UPDATE calendars SET owner=? WHERE name=?", (name, calendar))
    memory._exec(
        "INSERT INTO people(name, address, calendar, owner) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET address=excluded.address, calendar=excluded.calendar, owner=excluded.owner",
        (name, "" if owner else address.strip(), calendar, int(owner)))
    return Person(name=name, address="" if owner else address.strip(), calendar=calendar, owner=owner)


def calendars_shown(memory) -> set[str] | None:
    """The calendars whose entries this turn's agenda shows: their own and the shared ones
    (None: all of them, outside a turn)."""
    p = current()
    if p is None:
        return None
    mine = "" if (p.owner or not p.known) else p.name
    return {r["name"] for r in memory._query("SELECT name, owner FROM calendars") if r["owner"] in (mine, SHARED)}


def default_calendar(memory) -> str | None:
    """Where a new entry goes when none is named: the speaker's own calendar."""
    p = current()
    return p.calendar if p is not None and p.known else None
