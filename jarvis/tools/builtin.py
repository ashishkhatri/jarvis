"""First tools: time, memory, reminders."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import ToolContext, ToolRegistry


def _local_now(ctx: ToolContext) -> datetime:
    return datetime.now(ZoneInfo(ctx.settings.timezone))


def register_builtin_tools(registry: ToolRegistry) -> None:
    @registry.register(
        "get_time",
        "Get the current local date, time and day of the week.",
    )
    def get_time(ctx: ToolContext) -> str:
        now = _local_now(ctx)
        return now.strftime("%A %d %B %Y, %I:%M %p (%Z)").replace(" 0", " ")

    @registry.register(
        "remember",
        "Save something worth keeping about the user or their life. Use always=true only "
        "for short, lasting facts (name, family, preferences, routines) that should be "
        "known in every conversation; everything else is a normal note.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The thing to remember, as a full sentence."},
                "always": {"type": "boolean", "description": "Lasting key fact about the user.", "default": False},
            },
            "required": ["text"],
        },
    )
    def remember(ctx: ToolContext, text: str, always: bool = False) -> str:
        if always:
            fid = ctx.memory.add_fact(text)
            return f"Saved as key fact #{fid}."
        nid = ctx.memory.add_note(text)
        return f"Saved as note #{nid}."

    @registry.register(
        "recall",
        "Search everything you know about the user: key facts, notes, and past conversations from every "
        "device. Give 'query' for a topic ('the plumber', 'what the vet said'), 'day' (local YYYY-MM-DD) "
        "for what was talked about on a day ('yesterday'), or both. Use before saying you don't know.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for."},
                "day": {"type": "string", "description": "A local date, YYYY-MM-DD, to see that day's conversations."},
            },
        },
    )
    async def recall(ctx: ToolContext, query: str = "", day: str = "") -> str:
        notebook = ctx.extras.get("notebook")
        out = []
        if day and notebook:
            try:
                talks = notebook.on_day(day)
            except ValueError:
                return "Give the day as YYYY-MM-DD."
            if query:
                words = [w.lower() for w in query.split()]
                talks = [x for x in talks if any(w in f"{x['said']} {x['reply']}".lower() for w in words)] or talks
            out.append(f"Conversations on {day}:" if talks else f"No conversations on {day}.")
            out += [notebook.describe(x, with_day=False) for x in talks]
            return "\n".join(out)
        if not query:
            return "Give a query, a day, or both."
        facts = ctx.memory.search_facts(query)
        rows = await notebook.search(query, limit=6) if notebook else ctx.memory.search_notes(query, limit=5)
        out += [f"Key fact: {f['text']}" for f in facts]
        out += [f"Note #{r['id']} ({r['created'][:10]}): {r['text']}" for r in rows]
        if notebook:
            talks = await notebook.search_conversations(query, limit=5)
            if talks:
                out.append("From past conversations:")
                out += [notebook.describe(x) for x in talks]
        if not out:
            return ("Nothing matching that in notes or past conversations. Your key facts (in your "
                    "instructions) still stand; check them before saying you don't know.")
        return "\n".join(out)

    @registry.register(
        "forget",
        "Delete saved notes by their ids (get ids from recall). Deleting more than 3 notes "
        "at once needs the user's approval.",
        {
            "type": "object",
            "properties": {
                "note_ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["note_ids"],
        },
        needs_approval=lambda args: len(args.get("note_ids", [])) > 3,
    )
    def forget(ctx: ToolContext, note_ids: list[int]) -> str:
        deleted = [i for i in note_ids if ctx.memory.delete_note(int(i))]
        missing = sorted(set(note_ids) - set(deleted))
        msg = f"Deleted {len(deleted)} note(s)."
        if missing:
            msg += f" Not found: {missing}."
        return msg

    @registry.register(
        "set_quiet_hours",
        "Change quiet hours: when you don't speak up on your own (check-ins, follow-ups, news, "
        "non-urgent alerts). The user's own reminders still go off. Times are local, 24-hour HH:MM.",
        {"type": "object", "properties": {
            "start": {"type": "string", "description": "When quiet hours begin, e.g. 22:00"},
            "end": {"type": "string", "description": "When they end, e.g. 07:00"},
        }, "required": ["start", "end"]},
    )
    def set_quiet_hours(ctx: ToolContext, start: str, end: str) -> str:
        return save_quiet_hours(ctx.memory, ctx.settings, start, end)

    @registry.register(
        "set_reminder",
        "Schedule a reminder. 'when' is a local date and time in ISO format, e.g. "
        "2026-11-26T15:00. Work it out from the current time for relative requests "
        "like 'in 20 minutes'.",
        {
            "type": "object",
            "properties": {
                "when": {"type": "string", "description": "Local time, ISO 8601, e.g. 2026-11-26T15:00"},
                "text": {"type": "string", "description": "What to remind the user about."},
            },
            "required": ["when", "text"],
        },
    )
    def set_reminder(ctx: ToolContext, when: str, text: str) -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        try:
            due = datetime.fromisoformat(when)
        except ValueError:
            return f"Could not read the time {when!r}. Use ISO format like 2026-11-26T15:00."
        if due.tzinfo is None:
            due = due.replace(tzinfo=tz)
        if due <= datetime.now(tz):
            return "That time has already passed. Ask the user for a future time."
        from ..intents import to_you

        rid = ctx.memory.add_reminder(due.astimezone(timezone.utc).isoformat(timespec="seconds"), to_you(text))
        local = due.astimezone(tz).strftime("%A %I:%M %p").replace(" 0", " ")
        return f"Reminder #{rid} set for {local}."

    @registry.register(
        "schedule_followup",
        "Plan to check in with the user later about something they mentioned (an interview, "
        "a doctor's appointment, a delivery, a trip). 'when' is a local ISO time shortly after "
        "the event ends. Do this without being asked; don't tell the user unless they ask.",
        {
            "type": "object",
            "properties": {
                "when": {"type": "string", "description": "Local time, ISO 8601"},
                "about": {"type": "string", "description": "What to ask about, e.g. 'the job interview at Acme'"},
            },
            "required": ["when", "about"],
        },
    )
    def schedule_followup(ctx: ToolContext, when: str, about: str) -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        try:
            due = datetime.fromisoformat(when)
        except ValueError:
            return f"Could not read the time {when!r}."
        if due.tzinfo is None:
            due = due.replace(tzinfo=tz)
        if due <= datetime.now(tz):
            return "That time has passed; no follow-up scheduled."
        fid = ctx.memory.add_reminder(due.astimezone(timezone.utc).isoformat(timespec="seconds"), about, kind="followup")
        return f"Follow-up #{fid} scheduled for {due.astimezone(tz).strftime('%A %H:%M')}."

    @registry.register(
        "list_reminders",
        "List upcoming reminders.",
    )
    def list_reminders(ctx: ToolContext) -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        rows = ctx.memory.pending_reminders()
        if not rows:
            return "No upcoming reminders."
        out = []
        for r in rows:
            due = datetime.fromisoformat(r["due_utc"]).astimezone(tz)
            out.append(f"#{r['id']} {due.strftime('%a %d %b %H:%M')}: {r['text']}")
        return "\n".join(out)

    @registry.register(
        "cancel_reminder",
        "Cancel a reminder by its id (get ids from list_reminders).",
        {
            "type": "object",
            "properties": {"reminder_id": {"type": "integer"}},
            "required": ["reminder_id"],
        },
    )
    def cancel_reminder(ctx: ToolContext, reminder_id: int) -> str:
        ok = ctx.memory.set_reminder_status(int(reminder_id), "cancelled")
        return f"Reminder #{reminder_id} cancelled." if ok else f"No reminder #{reminder_id}."

    @registry.register(
        "set_pronunciation",
        "Save how to say a word out loud when the user corrects your pronunciation (names "
        "especially). 'spoken' is a phonetic respelling, e.g. word='Ashish', spoken='A-sheesh'. "
        "It is used for every future spoken reply.",
        {
            "type": "object",
            "properties": {
                "word": {"type": "string"},
                "spoken": {"type": "string", "description": "Phonetic respelling to say instead"},
            },
            "required": ["word", "spoken"],
        },
    )
    def set_pronunciation(ctx: ToolContext, word: str, spoken: str) -> str:
        from ..voice.engines import Pronunciations

        Pronunciations(ctx.settings.data_dir / "pronunciations.json").set(word, spoken)
        return f"From now on '{word}' will be said as '{spoken}'."


def save_quiet_hours(memory, settings, start: str, end: str) -> str:
    """Quiet hours, changed now and kept across restarts (they win over QUIET_START/QUIET_END)."""
    import json
    import re as _re

    def norm(t: str) -> str | None:
        m = _re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?\s*", t or "")
        if not m or int(m[1]) > 23 or int(m[2] or 0) > 59:
            return None
        return f"{int(m[1]):02d}:{int(m[2] or 0):02d}"

    s, e = norm(start), norm(end)
    if not s or not e:
        return f"Couldn't read {start!r} to {end!r}; use 24-hour times like 22:00 and 07:00."
    if s == e:
        return "Quiet hours need different start and end times."
    memory.put("quiet_hours", json.dumps({"start": s, "end": e}))
    settings.quiet_start, settings.quiet_end = s, e
    clock = lambda t: datetime.strptime(t, "%H:%M").strftime("%I:%M %p").lstrip("0")
    return f"Quiet hours are now {clock(s)} to {clock(e)}."
