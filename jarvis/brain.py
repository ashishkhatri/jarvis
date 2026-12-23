"""The conversation loop: build the prompt, call the model, run tools, repeat.

Voice, the web app and scheduled jobs all go through Brain.respond(), so they share one
memory, one tool list and one approval gate.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .approvals import ApprovalGate
from .memory import Memory
from .people import AUDIO as _AUDIO
from .people import address as people_address
from .tools import ToolContext, ToolRegistry

log = logging.getLogger(__name__)


def people_audio():
    """What was said this turn (int16, 16 kHz), if it was spoken."""
    return _AUDIO.get()

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

# Replies that promise an action. If one of these appears but no tool ran this turn,
# the model is sent back to actually do it (or correct itself).
_ACTION_VERBS = (r"set|add|save|note|remember|schedule|cancel|remove|delete|create|remind|update|change|"
                 r"make|log|record|check|look|find|skip|join|connect|call|phone|dial|ring|open|launch|"
                 r"start|try|do|book|move|put|send|turn|pause|mute|switch|lock|unlock|close|shut|dim|"
                 r"brighten|arm|disarm|activate|play|stop|restart|reboot|power|correct|fix|name")
# Any form of those: turned, switching, closes, saved, dimmed...
_ACTION_FORMS = rf"(?:{_ACTION_VERBS})(?:s|es|d|ed|ing|ped|med|ted|ned)?"
_PROMISE = re.compile(
    rf"\b(i'll|i will|i've|i have|i'm going to|i am going to|let me|let's)\s+"
    rf"(?:now\s+|go ahead and\s+|just\s+|quickly\s+|already\s+|try\s+(?:to\s+)?)?({_ACTION_FORMS})\b"
    r"|(?:^|[.!?]\s+)(joining|connecting|dialling|dialing|calling|ringing|opening|launching|setting|adding|"
    r"saving|scheduling|cancelling|canceling|deleting|removing|booking|moving|putting|sending|retrying|"
    r"saved|done|added|scheduled|cancell?ed|deleted|removed|booked|updated|changed|remembered|stored|"
    r"set|reminder set|all set|sorted|turned|switched|shutting|closing|"
    r"turning|switching|locking|unlocking|dimming)\b"
    r"|\bI\s+(checked|looked|searched|went through|saved|set|added|scheduled|cancell?ed|deleted|removed|"
    r"updated|changed|booked|turned|switched|locked|unlocked|closed|opened|dimmed|shut)\b"
    r"|\bconsider it done\b|\bon it\b"
    # describing an action as happening now: "the garage door is closing", "the lights are now off"
    r"|\b(?:is|are)\s+(?:now\s+)?(?:closing|opening|locking|unlocking|turning (?:off|on)|shutting|dimming)\b"
    r"|\b(?:is|are)\s+now\s+(?:off|on|closed|open|locked|unlocked|dimmed)\b"
    # promises to remember something for later, which only a saving tool can keep
    r"|\b(?:i'll|i will)\s+(?:use|keep|go with|call it|refer to)\b[^.?!]{0,40}\b(?:from now on|going forward|next time|in future)\b"
    r"|\b(?:i've|i have)\s+(?:noted|corrected|recorded|got)\s+(?:the|those|that|it|them)\b[^.?!]{0,30}\b(?:records?|entit|names?)",
    re.IGNORECASE,
)
# Claims that something HAS been done to the house or a device. Judged against what actually
# ran this turn: a read (home_status) doesn't make "the door is unlocked now" true.
_DONE_CLAIM = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+|now\s+|already\s+)?(?:run|ran|unlocked|locked|opened|closed|turned|switched|"
    r"activated|triggered|started|executed|fired|toggled|armed|disarmed|dimmed|shut)\b"
    r"|\b(?:is|are|should be|will be)\s+(?:now\s+)?(?:unlocked|locked|open|opened|closed|shut|on|off|armed|disarmed)"
    r"\s+now\b"
    r"|\b(?:is|are|should be)\s+now\s+(?:unlocked|locked|open|opened|closed|shut|on|off|armed|disarmed)\b"
    r"|\bshould be (?:unlocked|locked|open|closed|on|off)\b"
    r"|\b(?:it|that|the (?:script|lock|command))\s+(?:confirmed|reported|returned)\s+success"
    # saying something was saved or learned: only a saving tool makes that true
    r"|\bi(?:'ve| have)\s+(?:noted|saved|learned|learnt|remembered|stored|written down)\b"
    # saying something in his records was changed: cleared, merged, fixed, removed...
    r"|\bi(?:'ve| have)\s+(?:just\s+|now\s+|already\s+)?(?:cleared|merged|fixed|corrected|deleted|removed|"
    r"updated|changed|renamed|combined|tidied|cleaned up)\b",
    re.IGNORECASE,
)
# Asking for a yes in words, when no approval was actually requested (the tool asks for it).
_FAKE_CONFIRM = re.compile(r"\b(?:confirm with a yes|just (?:say|confirm)(?: with)? yes|say yes|"
                           r"(?:just )?confirm and i'll|give me a yes)\b", re.IGNORECASE)
_FAILED = re.compile(r"^\s*(?:error|failed)|^\s*no [a-z ]{1,20} (?:#\d+|matches)\b|\b(?:can't|cannot|couldn't|could not|failed|no device|not found|"
                     r"isn't available|unavailable|nothing (?:to|was))\b", re.IGNORECASE)
# Tools that only look things up: running one doesn't make an action claim true.
READ_ONLY = {"home_status", "get_time", "get_weather", "get_agenda", "get_event", "find_events", "recall",
             "show_lists", "tracker_status", "server_status", "web_search",
             "read_article", "read_headlines", "game_stats", "scores", "think_deeply", "morning_briefing"}
DONE_NUDGE = (
    "[Internal draft check. The user has NOT seen your draft above.] It says something has been done "
    "to the house or a device, but no action tool ran successfully this turn, so NOTHING has changed. "
    "If the user wants it done, call control_home now (it asks the user for approval itself when needed). "
    "Never say an action happened unless a tool result in this turn says so. Write the reply from "
    "scratch: no apology, and don't mention this check."
)
# The user asked for something to be done to the house: judged from THEIR words, so it doesn't
# matter how the reply is phrased ("Front door unlocked, sir." has no "I" and no "now").
_COMMAND = re.compile(
    r"^(?:(?:ok(?:ay)?|now|please|so|then|and|alright|jarvis|hey jarvis|can you|could you|would you|will you|"
    r"go ahead and|just)[,\s]+)*(?:turn|switch|unlock|lock|open|close|shut|run|start|activate|toggle|dim|"
    r"brighten|arm|disarm|set the (?:thermostat|temperature|lights?|heat|ac|a/c))\b"
    # ...but running a check is a look, not a change: "run the security check" is answered by reading
    r"(?!\s+(?:a |the |an |my )?(?:quick |full )?(?:security |safety |house |home )?"
    r"(?:check|scan|report|status|test|diagnostic)s?\b)", re.IGNORECASE)
_DO_ASK = re.compile(r"\b(?:shall i|should i|want me to|would you like me to|do you want me to)\b[^?]{0,80}"
                     r"\b(?:turn|switch|unlock|lock|open|close|run|start|activate|toggle|dim|arm|disarm)\b",
                     re.IGNORECASE)
# Replies that don't claim it was done: questions, refusals, "it's already locked".
def _withheld(reply: str, address: str) -> str:
    """What to say instead of a reply that claims something was done when nothing ran: which
    claim it was, so it's clear what didn't happen."""
    m = _DONE_CLAIM.search(reply)
    if m:
        sentences = re.split(r"(?<=[.!?])\s+", reply)
        pos = 0
        for s in sentences:
            start = reply.find(s, pos)
            if start <= m.start() < start + len(s):
                claim = s.strip()
                break
            pos = start + len(s)
        else:
            claim = m.group(0)
        return (f"I nearly told you \u201c{claim}\u201d, {address}, but that isn't true: nothing was done. "
                "Say the word and I'll do it properly.")
    return f"I haven't done that, {address}: nothing ran. Say the word and I'll do it properly."


_NOT_DONE = re.compile(r"\?\s*$|\b(?:haven't|have not|didn't|did not|can't|cannot|couldn't|could not|unable|"
                       r"already|isn't|is not|aren't|wasn't|won't|not able|no (?:such|device)|nothing ran)\b",
                       re.IGNORECASE)

CONFIRM_NUDGE = (
    "[Internal draft check. The user has NOT seen your draft above.] You asked the user to confirm in "
    "words, but no approval is waiting, so their 'yes' would do nothing. Call the tool now instead: it "
    "asks the user for approval itself when the action needs it. Don't mention this check."
)

# "I've already set it": about an earlier turn, true if something really was done lately.
_ALREADY = re.compile(r"\b(?:already|earlier|a moment ago|just now)\b", re.IGNORECASE)

PROMISE_NUDGE = (
    "[Internal draft check. The user has NOT seen your draft above.] It describes an action "
    "(setting, checking, saving, changing...) but no tool was called, so nothing has happened yet. "
    "If a tool can do it, call it now. Otherwise answer directly without describing an action. "
    "Write the reply the user will hear from scratch: no apology, and don't mention this check."
)

# Replies saying something isn't saved or known. Without a check this turn, that's a guess.
_DENIAL = re.compile(
    r"\b(?:don't|do not|didn't|did not|can't|cannot)\s+(?:have|find|see)\b[^.?!]{0,60}"
    r"\b(?:saved|stored|on record|on file|recorded|logged|set up|in my memory|in memory)\b"
    r"|\b(?:isn't|is not|wasn't|was not|aren't|are not|not)\s+(?:saved|stored|on record|on file|recorded|logged)\b"
    r"|\bno record of\b|\bnothing (?:saved|on record|on file|logged)\b",
    re.IGNORECASE,
)
DENIAL_NUDGE = (
    "[Internal draft check. The user has NOT seen your draft above.] It says something isn't saved or "
    "known, but you haven't checked this turn. Look again at the <context> block and at what you looked "
    "up earlier in this conversation. If it isn't there, call the tool that would find it (recall, "
    "get_agenda, find_events, show_lists, tracker_status). Say something "
    "isn't saved only if a check came back empty; otherwise say you're not sure. Never invent an "
    "explanation. Write the reply from scratch: no apology, and don't mention this check."
)

_YES = re.compile(r"^(yes|yeah|yep|yup|ya|sure|ok|okay|confirm(ed)?|approved?|do it|go ahead|go for it|"
                  r"please do|absolutely|affirmative|correct|definitely|that's right|right)\b", re.I)
_NO = re.compile(r"^(no|nope|nah|don't|do not|cancel( that| it)?|never ?mind|stop|leave it|deny|denied|"
                 r"negative|not now|wait)\b", re.I)
APPROVAL_WINDOW = 180  # seconds a spoken/typed yes or no counts as the answer to an approval


def _clock(hhmm: str) -> str:
    """'22:00' -> '10 PM', '07:30' -> '7:30 AM'."""
    h, m = (int(x) for x in hhmm.split(":"))
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''} {'AM' if h < 12 else 'PM'}"


def approval_outcome(result: str, name: str) -> str:
    """What to tell the user after an approved action, from the tool's own result."""
    r = " ".join(result.split())
    confirmed = re.search(r"Done and confirmed: (.+?)\.(?:\s|$)", r)
    unconfirmed = re.search(r"Sent, but NOT confirmed: (.+?)\. Tell the user", r)
    nothing = re.match(r"Nothing to do: (.+?)\.?$", r)
    if confirmed and not unconfirmed:
        return f"Done, {name}. {confirmed.group(1)[0].upper()}{confirmed.group(1)[1:]}."
    if confirmed and unconfirmed:
        return f"Partly, {name}: {confirmed.group(1)}, but {unconfirmed.group(1)}."
    if unconfirmed:
        return (f"I sent it, {name}, but I can't confirm it worked: {unconfirmed.group(1)}. "
                "You may want to check.")
    if nothing:
        return f"Nothing to do, {name}: {nothing.group(1)}."
    if re.match(r"^\s*(?:error|failed|nothing changed|couldn't|no device)", r, re.IGNORECASE):
        return f"That didn't work, {name}. {r.removeprefix('Error: ')}"
    return f"Done, {name}. {r}" if len(r) < 160 else f"Done, {name}."


def yes_or_no(text: str) -> str | None:
    t = re.sub(r"^(hey\s+)?jarvis[,\s]*", "", text.strip(), flags=re.I).strip(" .,!?").lower()
    if _NO.match(t):
        return "no"
    if _YES.match(t):
        return "yes"
    return None


_LISTY = re.compile(r"(\*\*|__|^\s*#{1,6}\s|^\s*[-*\u2022]\s+|^\s*\d+[.)]\s+)", re.M)
VOICE_NUDGE = ("[Internal format check. The user has NOT heard your draft above.] It will be spoken "
               "aloud but has lists or markdown. Rewrite it as natural speech: plain sentences, no "
               "lists, numbering, asterisks or symbols. For a schedule, flow it like a butler would: "
               "'At nine thirty you have...'. No apology, and don't mention this check.")

CHANNEL_NOTES = {
    "voice": ("This reply will be spoken aloud. One to three short sentences, the way you'd say them. "
              "Keep numbers, scores, times and dates in digits (they're converted to speech for you). "
              "No lists, markdown, abbreviations or URLs."),
    "text": "The user is typing. Keep it short unless they ask for detail.",
    "phone": ("The user is texting from the Jarvis app on their phone, possibly away from home. "
              "Keep it short; plain text, line breaks are fine, no markdown."),
}


def thinking_used(msg, usage=None) -> tuple[bool, int | None]:
    """(did the reply include hidden thinking, how many thinking tokens if the server says)."""
    extra = getattr(msg, "model_extra", None) or {}
    text = getattr(msg, "reasoning_content", None) or extra.get("reasoning_content") or extra.get("reasoning") or ""
    details = getattr(usage, "completion_tokens_details", None) if usage else None
    tokens = getattr(details, "reasoning_tokens", None) if details else None
    thought = bool(text) or bool(tokens) or "<think>" in (msg.content or "").lower()
    return thought, tokens


def clean_reply(text: str | None) -> str:
    """Remove hidden reasoning blocks some models emit, and trim."""
    if not text:
        return ""
    text = _THINK.sub("", text)
    # A reply cut off mid-think leaves an unclosed tag: drop everything before the close.
    if "</think>" in text.lower():
        text = re.split(r"</think>", text, flags=re.IGNORECASE)[-1]
    return text.strip()


def _tool_call_to_dict(tc) -> dict:
    return {
        "id": tc.id,
        "type": "function",
        "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
    }


# Per-request state. Each request (a web call, a room, the phone) runs in its own asyncio task,
# and each task sees its own copy of these, so two requests at once can't overwrite each
# other's (e.g. a room hearing something while the briefing is being gathered used to reset
# the briefing's longer reply limit).
_TURN: contextvars.ContextVar[dict | None] = contextvars.ContextVar("turn", default=None)
_MAX_TOKENS: contextvars.ContextVar[int | None] = contextvars.ContextVar("max_tokens", default=None)
_LESSON_APPLIES: contextvars.ContextVar[bool] = contextvars.ContextVar("lesson_applies", default=False)


def _per_request(var: contextvars.ContextVar):
    return property(lambda self: var.get(), lambda self, value: var.set(value))


class Brain:
    _turn = _per_request(_TURN)                                        # timings for this request
    _max_tokens = _per_request(_MAX_TOKENS)                            # a longer reply allowed this request
    _lesson_applies = _per_request(_LESSON_APPLIES)                    # a taught lesson covers this message

    def __init__(self, settings, memory: Memory, registry: ToolRegistry, gate: ApprovalGate, client):
        """`client` is an openai.AsyncOpenAI pointed at LM Studio (or anything with the same API)."""
        self.settings = settings
        self.memory = memory
        self.registry = registry
        self.gate = gate
        self.client = client
        # Request fields that switch thinking off/on for this model (see thinking.py).
        self.profile: dict = {"think_off": {}, "think_on": {}}
        # Conversation history only covers this run and the last half hour, so an old wrong
        # answer ("I don't know your name") can't keep being repeated by copying itself.
        self.started = datetime.now(timezone.utc)
        self.last_prompt_tokens = 0
        self.awaiting: dict[str, tuple[int, datetime]] = {}  # session -> (approval id, when asked)
        self.notebook = None                                 # long-term notes (set up in app.build)
        self.monitor = None                                  # server monitoring (set up in app.build)
        self.home = None                                     # Home Assistant (set up in app.build)
        self.briefing = None                                 # the morning briefing (set up in app.build)
        self.voices = None                                   # telling voices apart (set up in app.build)

    # --- prompt ------------------------------------------------------------
    def _persona(self) -> str:
        try:
            text = self.settings.persona_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = "You are Jarvis, a helpful personal assistant."
        return text.replace("{user_name}", self.settings.user_name)

    def build_system_prompt(self, channel: str) -> str:
        """The part of the prompt that stays the same from one request to the next.

        The model server reuses its work on an unchanged start of the prompt, and the tool
        definitions are placed after this text. Anything that changes every turn (the time,
        the agenda) therefore goes in build_context, with the user's message, not here.
        """
        facts = self.memory.list_facts()
        facts_block = "\n".join(f"- {f['text']}" for f in facts) or "- (nothing saved yet)"
        return (
            f"{self._persona().strip()}\n\n"
            f"# Key facts about the user (from your permanent memory; these are true even if "
            f"earlier replies in the chat said otherwise)\n{facts_block}\n\n"
            f"# Your setup (true and current; answer questions about yourself from this)\n{self._setup_block()}\n\n"
            f"# This conversation\n{CHANNEL_NOTES.get(channel, CHANNEL_NOTES['text'])}\n\n"
            f"# Live context\nThe user's latest message begins with a <context> block written by the app, "
            f"not by the user: the current time, the agenda and what's scheduled, always up to date. "
            f"Use it; don't mention it."
        )

    def build_context(self, text: str, related: str | None = None) -> str:
        """The parts that change every turn, sent with the user's message."""
        tz = ZoneInfo(self.settings.timezone)
        local = datetime.now(tz)
        now = local.strftime("%A %d %B %Y, %I:%M %p %Z").replace(" 0", " ")
        if local.hour < 5:
            # Around midnight people (and models) slip into calling the coming day "tomorrow".
            tomorrow = local + timedelta(days=1)
            now += (f"\nIt's after midnight: today is {local.strftime('%A')} {local.day} {local.strftime('%B')}, "
                    f"and 'tomorrow' means {tomorrow.strftime('%A')} {tomorrow.day} {tomorrow.strftime('%B')}. "
                    f"A question about the schedule with no day named is about today.")
        try:
            home = json.loads(self.memory.get("home_location") or "null")
        except ValueError:
            home = None
        now += (f"\nHome: {home['label']} (where the weather and local times are for)" if home else
                "\nHome: not saved yet (ask which city they live in, then set_home_location)")
        out = (
            f"# Right now\n{now}\n\n"
            f"# Agenda (complete and already worked out; type \"event\" = calendar appointments, "
            f"the others are things you announce)\n"
            f"{self._agenda_block(tz)}\n\n"
            f"# What's scheduled (use these ids with change_event and cancel_event)\n{self._schedule_block(tz)}"
        )
        who = self._who_block()
        if who:
            out += "\n\n# Who's speaking\n" + who
        if related is None:
            related = self._related_notes(text)
        if related:
            out += "\n\n# Notes that may be relevant (from your memory)\n" + related
        return out

    def _who_block(self) -> str:
        """Who's talking, once Jarvis knows anyone's voice (people.py)."""
        from . import people

        p = people.current()
        if p is None or self.voices is None or not self.voices.known():
            return ""
        if not p.known:
            return ("A voice you don't recognise (a guest, or the TV). Help as usual, but you can't do "
                    "anything that needs approval for them; say so if they ask.")
        if p.owner:
            return f"{p.name} (the user)."
        return (f"{p.name}, not {people.owner_person(self.memory).name}. Address her or him as "
                f"\"{p.address or p.name}\", not \"{self.settings.user_name}\". The agenda above is {p.name}'s; "
                f"entries you add go on the {p.calendar} calendar unless another is named. Key facts and "
                f"notes you save now are kept as {p.name}'s.")

    def _agenda_block(self, tz) -> str:
        from .routines import agenda_text

        today = datetime.now(tz).date()
        return agenda_text(self.memory, tz, today, 3, today) + "\nFor other dates, use get_agenda."

    def _schedule_block(self, tz) -> str:
        from .events import describe_repeat
        from .people import calendars_shown

        shown = calendars_shown(self.memory)   # the speaker's own calendars and shared ones

        def theirs(calendar) -> bool:
            return shown is None or calendar in shown

        lines = []
        for r in self.memory._query("SELECT * FROM events WHERE kind IN ('reminder','briefing') "
                                    "AND (rrule IS NOT NULL OR rdates != '[]') ORDER BY kind, id"):
            if not theirs(r["calendar"]):
                continue
            hhmm = datetime.fromisoformat(r["start"]).strftime("%I:%M %p").lstrip("0")
            what = "Morning briefing" if r["kind"] == "briefing" else f"Repeating reminder: {r['title']}"
            extra = [describe_repeat(r["rrule"]) or "on set dates"]
            if r["skip_holidays"]:
                extra.append("not on US federal holidays")
            if not r["enabled"]:
                extra.append("paused")
            lines.append(f"- #{r['id']} {what}, {hhmm} {', '.join(extra)} ({r['calendar']} calendar)")
        for r in [r for r in self.memory.pending_reminders(kind="reminder") if theirs(r["calendar"])][:10]:
            due = datetime.fromisoformat(r["due_utc"]).astimezone(tz)
            lines.append(f"- One-off reminder #{r['id']} {due.strftime('%a %d %b %I:%M %p')}: {r['text']}")
        since = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat(timespec="seconds")
        for r in self.memory._query(
                "SELECT e.title, e.first_utc, l.what, e.calendar FROM occurrence_log l JOIN events e ON e.id=l.event_id "
                "WHERE e.kind='reminder' AND e.rrule IS NULL AND l.what IN ('done','missed') AND e.first_utc >= ? "
                "ORDER BY e.first_utc", (since,)):
            if not theirs(r["calendar"]):
                continue
            due = datetime.fromisoformat(r["first_utc"]).astimezone(tz)
            lines.append(f"- Already announced at {due.strftime('%I:%M %p').lstrip('0')}: {r['title']}"
                         + (" (missed while you were away)" if r["what"] == "missed" else ""))
        try:
            from .trackers import all_status

            tracked = all_status(self.memory, tz)
            lines.append("Trackers (call log_event when one happens):\n" + tracked if tracked else
                         "Trackers: none set up yet. Nothing is being tracked until setup_tracker is called; "
                         "notes about a schedule are not a tracker.")
        except Exception:
            pass
        try:
            from .lists import all_lists

            lists = all_lists(self.memory)
            if lists:
                # The items themselves, so "what's on my shopping list?" needs no tool call.
                out = ["Lists (complete; ticked-off items left out):"]
                for l in lists:
                    open_items = [i["text"] for i in l["items"] if not i["done"]]
                    shown = ", ".join(open_items[:25]) + (f", and {len(open_items) - 25} more (show_lists)"
                                                         if len(open_items) > 25 else "")
                    out.append(f"- {l['name']}: {shown or 'empty'}")
                lines.append("\n".join(out))
        except Exception:
            pass
        try:
            from .promises import summary_lines

            owed = summary_lines(self.memory, tz)
            lines.append("Open promises (things the user said they'd do; update_promise when they finish "
                         "or drop one):\n" + "\n".join(f"- {x}" for x in owed) if owed else
                         "Open promises: none.")
            servers = self.monitor.context_line(tz) if self.monitor else None
            if servers:
                lines.append(servers)
        except Exception:
            pass
        return "\n".join(lines) or "- (nothing scheduled)"

    def build_messages(self, text: str, session: str, channel: str, related: str | None = None,
                       home: str | None = None) -> list[dict]:
        messages = [{"role": "system", "content": self.build_system_prompt(channel)}]
        cutoff = max(self.started, self.fresh_start(), datetime.now(timezone.utc) - timedelta(minutes=30))
        since = cutoff.isoformat(timespec="seconds")
        # One conversation, whichever device it happens on: what was just said on the phone
        # is still in view when the user carries on in a room.
        rows = (self.memory.recent_messages(session, self.settings.history_messages, since)
                if session in ("selftest", "bench") else
                self.memory.recent_conversation(self.settings.history_messages, since))
        from .lessons import _phrase_pattern, private_phrases

        hidden = [_phrase_pattern(p) for p in private_phrases(self.memory)]
        skip_reply = False
        for row in rows:
            content = row["content"] or ""
            # The exchange where a shortcut phrase was taught (or mentioned) is left out entirely:
            # even blanked, "when I say [private phrase], check the house" tells the model a phrase
            # exists, and it starts guessing which sentences are it.
            if any(h.search(content) for h in hidden):
                skip_reply = row["role"] == "user"
                continue
            if skip_reply and row["role"] == "assistant":
                skip_reply = False
                continue
            skip_reply = False
            messages.append({"role": row["role"], "content": content})
        context = self.build_context(text, related)
        if home:
            context += "\n\n# " + home
        done = "\n".join(line for line in self._recent_actions(session, since).splitlines()
                         if not any(h.search(line) for h in hidden))
        if done:
            context += ("\n\n# What you looked up or did in this conversation (results included; "
                        "this is what your earlier replies were based on)\n" + done)
        messages.append({"role": "user", "content": f"<context>\n{context}\n</context>\n\n{text}"})
        # Shortcut phrases (current or deleted) never reach the model, wherever they turn up:
        # the conversation so far, notes, what was done, earlier conversations.
        from .lessons import private_phrases, scrub

        phrases = private_phrases(self.memory)
        if phrases:
            for m in messages[1:]:
                if isinstance(m.get("content"), str):
                    m["content"] = scrub(m["content"], phrases)
        return messages

    def fresh_start(self) -> datetime:
        """When the user last asked for a clean slate: nothing said before it is in view."""
        raw = self.memory.get("fresh_start")
        try:
            return datetime.fromisoformat(raw) if raw else self.started
        except ValueError:
            return self.started

    def start_fresh(self) -> None:
        # Times are stored to the second: start just after this one, so the request itself is out of view too.
        self.memory.put("fresh_start", (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(timespec="seconds"))

    def _recent_actions(self, session: str, since: str, limit: int = 12) -> str:
        """The tool calls and results behind recent replies, which the chat history leaves out."""
        own = session in ("selftest", "bench")
        where, theirs = self.memory._theirs()   # each person's own conversation (people.py)
        rows = self.memory._query(
            "SELECT content, created FROM messages WHERE role='tool' AND created >= ? "
            "AND content NOT LIKE '[promise check]%' AND content NOT LIKE 'quick_command()%' "
            + ("AND session=? " if own else "AND session NOT IN ('selftest','bench') ") + where.strip() + " "
            + "ORDER BY id DESC LIMIT ?", ((since, session) if own else (since,)) + theirs + (limit,))
        tz = ZoneInfo(self.settings.timezone)
        out = []
        for r in reversed(rows):
            at = datetime.fromisoformat(r["created"]).astimezone(tz).strftime("%I:%M %p").lstrip("0")
            line = " ".join(r["content"].split())
            out.append(f"- {at}: {line[:400] + '…' if len(line) > 400 else line}")
        return "\n".join(out)

    def _setup_block(self) -> str:
        """How Jarvis is set up, so questions about his own settings get real answers."""
        s = self.settings
        lines = [
            f"- Quiet hours {_clock(s.quiet_start)} to {_clock(s.quiet_end)}: your own check-ins, follow-ups "
            f"and promise questions wait until they end; reminders the user set still go off.",
            (f"- A spoken heads-up {s.event_alert_minutes} minutes before each timed calendar event."
             if s.event_alert_minutes else "- No heads-up before calendar events (turned off)."),
            f"- After you answer by voice, you keep listening {int(s.followup_seconds)} seconds for a follow-up "
            f"without the wake word.",
            ("- Reminders and announcements are also pushed to the user's phone"
             + (", with your voice attached." if s.ntfy_voice else ".")) if s.ntfy_url else
            "- Phone push notifications aren't set up.",
            ("- Notes are searched by meaning and by keyword." if s.embed_model else
             "- Notes are searched by keyword only (no embedding model set)."),
            f"- The language model is {s.llm_model}.",
        ]
        try:
            from .voice.engines import Pronunciations

            said = Pronunciations(s.data_dir / "pronunciations.json").load()
            if said:
                lines.append("- Pronunciations the user taught you: " + "; ".join(
                    f"{w} is said '{p}'" for w, p in list(said.items())[:20]))
        except Exception:
            pass
        try:
            from .web import app_version

            lines.append(f"- You are Jarvis version {app_version()}.")
        except Exception:
            pass
        return "\n".join(lines)

    _STOP = set("a an the is are was were be to of and or in on at for with my me i you your it its this "
                "that what when where who why how do does did can could would will shall should her his "
                "their our we they he she him them please jarvis hey okay ok so just about any some".split())

    def _related_notes(self, text: str, limit: int = 3) -> str:
        """Search memory with the user's words, so Jarvis sees relevant notes without having to ask."""
        words = [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in self._STOP and len(w) > 2]
        if not words:
            return ""
        try:
            rows = self.memory.search_notes(" ".join(words), limit=limit)
        except Exception:
            return ""
        return "\n".join(f"- #{r['id']}: {r['text']}" for r in rows)

    # Arguments that are times or free text, not the name of a thing.
    _NOT_NAMES = {"when", "date", "time", "start", "end", "due", "due_local", "at", "every", "per", "text",
                  "note", "notes", "message", "body", "content", "reason", "url", "question", "lesson",
                  "situation", "source", "phrase", "description", "summary", "answer", "month", "from", "to"}

    def _taught_about(self, raw_args: str) -> str:
        """Lessons and notes about the things a tool call names, that weren't already in view.

        Lessons and notes are first picked by the user's words; but "I took my medicine" doesn't
        say "Prilosec", and the lesson about Prilosec only applies once Jarvis has worked out
        that's what was meant. A tool call names it (log_event tracker=Prilosec), so look again
        by that name, and hand him what he was taught about it before he answers."""
        from . import lessons

        shown = getattr(self, "_shown", None)
        if shown is None:
            return ""
        try:
            args = json.loads(raw_args) if raw_args else {}
        except json.JSONDecodeError:
            return ""
        if not isinstance(args, dict):
            return ""
        names = [v.strip() for k, v in args.items() if isinstance(v, str) and k not in self._NOT_NAMES
                 and v.strip() and len(v) <= 60 and len(v.split()) <= 5]
        people_names = {r["name"].lower() for r in self.memory._query("SELECT name FROM people")} \
            if self.memory._query("SELECT name FROM sqlite_master WHERE name='people'") else set()
        from .events import DEFAULT_CALENDAR

        people_names |= {self.settings.user_name.lower(), DEFAULT_CALENDAR.lower()}
        out = []
        for name in names:
            key = " ".join(lessons.name_words(name, people_names))
            if not key or key in shown["names"]:
                continue
            shown["names"].add(key)
            try:
                found = [r for r in lessons.about(self.memory, name, people_names) if r["id"] not in shown["lessons"]]
                notes = [n for n in lessons.notes_about(self.memory, name, people_names)
                         if n["id"] not in shown["notes"]]
            except Exception:
                log.exception("Looking up what was taught about %r failed", name)
                continue
            shown["lessons"] |= {r["id"] for r in found}
            shown["notes"] |= {n["id"] for n in notes}
            if found:
                log.info("Lessons about %r, found by name after the tool call: %s", name, [r["id"] for r in found])
            out += [f"- [lesson #{r['id']}] When {r['situation']}: {r['lesson']}" for r in found]
            out += [f"- [note #{n['id']}] {n['text']}" for n in notes]
        if not out:
            return ""
        return ("What the user has taught you about this (follow the lessons now, as part of this "
                "request):\n" + "\n".join(out))

    # --- tools -------------------------------------------------------------
    async def _run_tool(self, name: str, raw_args: str, ctx: ToolContext) -> str:
        started = time.monotonic()
        try:
            return await self._run_tool_inner(name, raw_args, ctx)
        finally:
            if self._turn is not None:  # (tools also run outside a request, e.g. from the web app)
                self._turn["tools"].append((name, time.monotonic() - started))

    async def _run_tool_inner(self, name: str, raw_args: str, ctx: ToolContext) -> str:
        tool = self.registry.get(name)
        if tool is None:
            return f"Error: there is no tool called {name!r}."
        try:
            args = json.loads(raw_args) if raw_args else {}
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            return f"Error: could not read the arguments ({exc}). Try again with valid JSON."
        if tool.requires_approval(args):
            from . import people

            who = people.current()
            if who is not None and not who.known:
                log.info("Not asking approval for %s: a voice Jarvis doesn't recognise", name)
                return ("Not done: this needs approval, and you don't recognise this voice. Only someone "
                        "whose voice you know can ask for it.")
            result = await self.gate.request(name, args)
            row = self.memory.pending_approvals()
            if row:
                self.awaiting[ctx.session] = (row[-1]["id"], datetime.now(timezone.utc))
            return result
        try:
            return await tool.run(ctx, args)
        except TypeError as exc:
            return f"Error: wrong arguments for {name} ({exc})."
        except Exception as exc:  # report, don't crash the conversation
            log.exception("Tool %s failed", name)
            return f"Error: {name} failed ({exc})."

    def _check_truncation(self, resp, messages, tools) -> None:
        """Warn loudly if the server read far less than we sent (its context is too small)."""
        usage = getattr(resp, "usage", None)
        read = getattr(usage, "prompt_tokens", None) if usage else None
        if not read:
            log.info("The server didn't report how many tokens it read.")
            return
        sent_chars = sum(len(str(m.get("content", ""))) for m in messages) + len(json.dumps(tools or []))
        expected = sent_chars / 4  # rough tokens
        self.last_prompt_tokens = read
        log.info("Model read %d prompt tokens (sent ~%d)", read, int(expected))
        if read < expected * 0.6:
            log.warning(
                "The model only read ~%d tokens of a ~%d-token request: LM Studio's context length "
                "for this model is too small and it is cutting Jarvis's instructions and memory. "
                "Set Context Length to 32768 in LM Studio and reload the model.", read, int(expected))

    # --- while the model is unreachable ------------------------------------------
    HELD_KEY = "held_for_model"

    def hold_for_model(self, text: str, session: str) -> None:
        """Keep a message that needs the model until it can be reached (see catch_up)."""
        held = json.loads(self.memory.get(self.HELD_KEY) or "[]")
        held.append({"text": text, "session": session, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        self.memory.put(self.HELD_KEY, json.dumps(held[-30:]))

    def held_for_model(self) -> list[dict]:
        return json.loads(self.memory.get(self.HELD_KEY) or "[]")

    async def catch_up(self) -> list[str]:
        """Once the model answers again, handle what was kept while it couldn't be reached: per
        conversation, everything said, in one request (people repeat themselves when they're not
        understood). Returns the replies."""
        held = self.held_for_model()
        if not held or not await self.model_reachable():
            return []
        self.memory.put(self.HELD_KEY, "[]")
        tz = ZoneInfo(self.settings.timezone)
        replies = []
        for session in dict.fromkeys(h["session"] for h in held):
            lines = []
            for h in (h for h in held if h["session"] == session):
                at = datetime.fromisoformat(h["at"]).astimezone(tz).strftime("%I:%M %p").lstrip("0")
                lines.append(f"- At {at}: {h['text']}")
            now = datetime.now(tz).strftime("%I:%M %p").lstrip("0")
            request = (f"[While my thinking model couldn't be reached, the user said this; I told them I'd take care "
                       f"of it when it was back. It's now {now}. Handle it now, using the times it was said (a dose "
                       f"\"at 12:50\" happened at 12:50). If they said the same thing more than once, do it once. "
                       f"If something was due at a time that has now passed, say so rather than doing it late. Then "
                       f"tell them briefly what you did.]\n" + "\n".join(lines))
            try:
                replies.append(await self.respond(request, session=session, log_user=False))
            except Exception:
                log.exception("Catching up on kept messages failed")
                for h in held:
                    if h["session"] == session:
                        self.hold_for_model(h["text"], session)   # keep them for the next try
        return replies

    async def model_reachable(self) -> bool:
        """Is the model server answering at all? A plain connection, at most ~1.5 s, remembered for
        20 s. A PC that's off or asleep doesn't refuse connections, it just never answers, so
        without this every request would wait out the full timeout (and retries) first."""
        from urllib.parse import urlparse

        now = time.monotonic()
        cached = getattr(self, "_reachable", None)
        if cached and now - cached[1] < 20:
            return cached[0]
        if not hasattr(self.client, "with_options"):   # tests' fake model: always there
            return True
        url = urlparse(self.settings.llm_base_url)
        port = url.port or (443 if url.scheme == "https" else 80)
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(url.hostname, port), timeout=1.5)
            writer.close()
            ok = True
        except (OSError, asyncio.TimeoutError):
            ok = False
        if not ok and (not cached or cached[0]):
            log.warning("Can't reach the model at %s:%s", url.hostname, port)
        self._reachable = (ok, now)
        return ok

    def _acted_recently(self, session: str, minutes: int = 15) -> bool:
        """Did an action (not a lookup) succeed in this conversation in the last few minutes?"""
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        for r in self.memory._query("SELECT content FROM messages WHERE session=? AND role='tool' AND created>=?",
                                    (session, since)):
            line = r["content"]
            name = line.split("(", 1)[0].strip()
            if line.startswith("[") or name in READ_ONLY:
                continue
            result = line.split(" -> ", 1)[1] if " -> " in line else ""
            if result and not _FAILED.search(result[:300]):
                return True
        return False

    def expect_answer(self, approval_id: int) -> None:
        """Jarvis just asked about this aloud (not in one conversation): the next plain yes or no,
        from whichever room or the phone, answers it."""
        self.awaiting["*"] = (approval_id, datetime.now(timezone.utc))

    async def _answer_approval(self, text: str, session: str, ctx: ToolContext,
                               by_voice_ok: bool = True) -> str | None:
        """If we just asked for approval in this conversation, a plain yes/no answers it, in code.
        by_voice_ok=False (a locked phone): a spoken "yes" doesn't approve; "no" still denies."""
        key = session if session in self.awaiting else "*"   # "*": asked aloud everywhere (email finds)
        pending = self.awaiting.get(key)
        if not pending:
            return None
        approval_id, asked = pending
        row = self.memory.get_approval(approval_id)
        expired = (datetime.now(timezone.utc) - asked).total_seconds() > APPROVAL_WINDOW
        if row is None or row["status"] != "pending" or expired:
            self.awaiting.pop(key, None)
            return None
        answer = yes_or_no(text)
        if answer is None:
            return None  # talking about something else; the approval stays open for a moment
        from . import people

        if answer == "yes" and (who := people.current()) is not None and not who.known:
            log.info("Approval #%s: a yes from a voice Jarvis doesn't recognise, not taken", approval_id)
            return "I don't recognise your voice, so I can't take a yes for that."
        if answer == "yes" and not by_voice_ok:
            log.info("Approval #%s: spoken yes from a locked phone, not taken", approval_id)
            return (f"Your phone is locked, {people_address(self.settings)}, so I can't take a yes for that by voice. "
                    "Unlock it and tap Approve on the notification.")
        self.awaiting.pop(key, None)
        if answer == "yes":
            result = await self.gate.approve(approval_id, ctx)
            log.info("Approval #%s approved by the user: %s", approval_id, result)
            self.memory.log(session, "tool", f"[approval #{approval_id} approved] {result}")
            # Said in code, straight from the result. (The model would be reading house states from
            # before the action ran, and has told the user a door was still locked when it wasn't.)
            return approval_outcome(result, people_address(self.settings))
        self.gate.deny(approval_id)
        log.info("Approval #%s denied by the user", approval_id)
        self.memory.log(session, "tool", f"[approval #{approval_id} denied]")
        return f"Understood, {people_address(self.settings)}. I've left it as it is."

    # --- main loop ---------------------------------------------------------
    async def respond(self, text: str, session: str = "default", channel: str = "text", notify=None,
                      voice_approval: bool = True, log_user: bool = True, audio=None) -> str:
        """notify(text) is an optional async callback for interim messages (\"one moment...\").
        voice_approval=False: a spoken "yes" can't approve anything (the phone is locked).
        audio: what was said (int16, 16 kHz), so Jarvis can tell who's talking (people.py)."""
        from . import people

        if audio is not None and self.voices is not None and session in self.voices.learning:
            return await asyncio.to_thread(self._learning_voice, text, session, audio)
        t0 = time.monotonic()
        speaker = await asyncio.to_thread(self._speaker, session, audio)   # (the voice model is real work)
        self._voice_secs = time.monotonic() - t0 if audio is not None else None
        tokens = (people.CURRENT.set(speaker), people.AUDIO.set(audio))
        try:
            return await self._respond_as(text, session, channel, notify, voice_approval, log_user)
        finally:
            people.CURRENT.reset(tokens[0])
            people.AUDIO.reset(tokens[1])

    def _speaker(self, session: str, audio):
        """Who's talking: by voice when Jarvis knows some; typed, or before any voice is known, the owner."""
        from . import people

        voices = self.voices
        if audio is None or voices is None or not voices.known():
            return people.owner_person(self.memory)
        try:
            person, score = voices.identify(audio, session)
        except Exception:
            log.exception("Couldn't tell who was talking")
            return people.owner_person(self.memory)
        log.info("Voice: %s (%s)", person.name if person.known else "not recognised",
                 f"match {score:.2f}" if score is not None else "too short: the last speaker")
        return person

    def _learning_voice(self, text: str, session: str, audio) -> str:
        """Learning someone's voice: what they say is a sample, not a request (see learn_voice)."""
        from . import people
        from .voice.session import is_dismissal

        state = self.voices.learning[session]
        learner = people.person_named(self.memory, state.name)
        token = people.CURRENT.set(learner)            # what's said is logged as theirs
        try:
            return self._learning_turn(text, session, audio, state)
        finally:
            people.CURRENT.reset(token)

    def _learning_turn(self, text: str, session: str, audio, state) -> str:
        from . import people
        from .voice.session import is_dismissal

        self.memory.log(session, "user", text)
        if is_dismissal(text):
            self.voices.learning.pop(session, None)
            reply = f"Alright, I've stopped learning {state.name}'s voice."
        else:
            name, left = self.voices.learn(session, audio)
            person = people.person_named(self.memory, name)
            if left < 0:
                reply = "A little longer, please. Say a whole sentence."
            elif left:
                reply = f"Got it. {left} more." if left > 1 else "Got it. One more."
            else:
                to = (person.address or person.name) if person and not person.owner else self.settings.user_name
                reply = f"Thank you, {to}. I'll know your voice from now on."
        self.memory.log(session, "assistant", reply)
        return reply

    async def _respond_as(self, text: str, session: str, channel: str, notify, voice_approval: bool,
                          log_user: bool) -> str:
        self._turn = {"model": [], "tools": [], "steps": []}
        voice, self._voice_secs = getattr(self, "_voice_secs", None), None
        if voice is not None:
            self._turn["steps"].append(("who's talking", voice))
        started = time.monotonic()
        try:
            reply = await self._respond(text, session, channel, notify, voice_approval, log_user)
            if self.notebook and self._turn["model"]:  # skip fast-path and yes/no answers
                self.notebook.after_turn(text, reply, session)
            return reply
        finally:
            t = self._turn
            if t["model"] or t["tools"]:
                model = sum(x for x, _ in t["model"])
                tools = ", ".join(f"{n} {x:.1f} s" for n, x in t["tools"]) or "none"
                steps = "".join(f"; {n} {x:.1f} s" for n, x in t.get("steps", []))
                log.info("Turn took %.1f s: model %.1f s over %d call(s) [%s]; tools: %s%s",
                         time.monotonic() - started, model, len(t["model"]),
                         ", ".join(f"{x:.1f} s" for x, _ in t["model"]), tools, steps)

    async def scheduled_briefing(self, material: dict, session: str) -> str:
        """The briefing on its own schedule (nobody asked): every part, joined into one."""
        self._turn = {"model": [], "tools": []}
        system = {"role": "system", "content": self.build_system_prompt("voice")}
        return await self._briefing_in_parts(system, material, session, None)

    async def _briefing_in_parts(self, system: dict, material: dict, session: str, notify) -> str:
        """The morning briefing, one part at a time (see Briefing.PARTS). The parts are written one
        after another in the background; with notify (a room or the phone), each is spoken as soon
        as it's ready while the next is written, and the last is returned to be spoken as the reply.
        Without it (text chat), they're joined into one reply."""
        requests = self.briefing.part_requests(material)
        extra = {**self.settings.llm_extra_body, **self.profile.get("think_off", {})}
        client = self.client
        if hasattr(client, "with_options"):
            client = client.with_options(timeout=max(self.settings.llm_timeout, self.settings.llm_think_timeout))
        limit = self.settings.briefing_max_tokens

        async def write(i: int, request: str) -> str:
            messages = [system, {"role": "user", "content": request}]
            started = time.monotonic()
            resp = await client.chat.completions.create(
                model=self.settings.llm_model, messages=messages, temperature=self.settings.llm_temperature,
                max_tokens=limit, **({"extra_body": extra} if extra else {}))
            secs = time.monotonic() - started
            usage = getattr(resp, "usage", None)
            self._turn["model"].append((secs, getattr(usage, "prompt_tokens", None)))
            if self.settings.llm_trace:
                from .trace import record

                record(self.settings.data_dir / "llm-trace.jsonl", session, i + 1, messages, None, resp, secs,
                       max_tokens=limit)
            finish = getattr(resp.choices[0], "finish_reason", None)
            log.info("Briefing part %d of %d: %.1f s, %s reply tokens%s", i + 1, len(requests), secs,
                     getattr(usage, "completion_tokens", "?"),
                     " (CUT OFF at the reply limit)" if finish == "length" else "")
            return (resp.choices[0].message.content or "").strip()

        written: asyncio.Queue = asyncio.Queue()

        async def produce() -> None:
            for i, request in enumerate(requests):
                try:
                    await written.put(await write(i, request))
                except Exception:
                    log.exception("Briefing part %d failed", i + 1)
                    await written.put("")

        producer = asyncio.create_task(produce())
        parts: list[str] = []
        unspoken = ""   # with notify: the last part, left for the caller to speak as the reply
        try:
            for i in range(len(requests)):
                part = await written.get()
                if not part:
                    continue
                parts.append(part)
                if notify and i < len(requests) - 1:
                    await notify(part)   # spoken now, while the next part is written
                else:
                    unspoken = part
        finally:
            producer.cancel()
        if not parts:
            return f"Sorry, {people_address(self.settings)}, I couldn't put the briefing together just now."
        self.memory.log(session, "assistant", "\n\n".join(parts))
        if notify:
            return unspoken or f"That's the briefing, {people_address(self.settings)}."
        return "\n\n".join(parts)

    async def prepare_messages(self, text: str, session: str, channel: str) -> list[dict]:
        """Everything sent to the model for this message: the system prompt, recent
        conversation, and the <context> block (notes, the house, the briefing, what was done)."""
        related = None
        self._shown = {"lessons": set(), "notes": set(), "names": set()}   # see _taught_about
        if self.notebook:
            found = await self.notebook.search(text, limit=3, strict=True)
            self._shown["notes"] |= {n["id"] for n in found}
            related = "\n".join(f"- #{n['id']}: {n['text']}" for n in found)
            # Earlier conversations about the same thing, from before what's already in view.
            window = max(self.started, self.fresh_start(), datetime.now(timezone.utc) - timedelta(minutes=30))
            talks = await self.notebook.search_conversations(
                text, limit=2, before=window.isoformat(timespec="seconds"), strict=True)
            from .lessons import _phrase_pattern, private_phrases

            hidden = [_phrase_pattern(p) for p in private_phrases(self.memory)]
            talks = [x for x in talks if not any(h.search(self.notebook.describe(x)) for h in hidden)]
            # After "start fresh", nothing from before it is brought up unasked.
            fresh = self.memory.get("fresh_start")
            if fresh:
                talks = [x for x in talks if x["created"] >= fresh]
            if talks:
                related += ("\n" if related else "") + "Earlier conversations:\n" + "\n".join(
                    f"- {self.notebook.describe(x)}" for x in talks)
        home = None
        if self.home and self.home.enabled:
            try:
                home = await self.home.context_block()
            except Exception:
                log.exception("Reading Home Assistant failed")
        recent = self.briefing.recent_for_context() if self.briefing else None
        if recent:
            home = (home + "\n\n# " if home else "") + recent
        # How the user has taught him to do things: these go first, so they're hard to miss.
        from . import lessons

        self._lesson_applies = False
        try:
            found, self._lesson_applies = await lessons.find(self.notebook, self.memory, text)
        except Exception:
            log.exception("Looking up lessons failed")
            found = []
        self._shown["lessons"] |= {r["id"] for r in found}
        block = lessons.context_block(found)
        if block:
            home = block + ("\n\n# " + home if home else "")
        return self.build_messages(text, session, channel, related, home)

    async def _respond(self, text: str, session: str, channel: str, notify, voice_approval: bool = True,
                       log_user: bool = True) -> str:
        self._max_tokens = self.settings.briefing_max_tokens if text.startswith("[Morning briefing") else None
        text = text.strip()
        if not text:
            return ""
        ctx = ToolContext(memory=self.memory, settings=self.settings, session=session, channel=channel,
                          extras={"notebook": self.notebook} if self.notebook else {})
        if notify:
            ctx.extras["notify"] = notify
        said = text
        from . import lessons as _lessons

        shortcut = _lessons.phrase_for(self.memory, text)
        if shortcut:  # a phrase they taught: it means what they said it means
            log.info("Spoken shortcut (lesson #%s): handling it as %r", shortcut["id"], shortcut["lesson"])
            text = shortcut["lesson"]
        t0 = time.monotonic()
        online = await self.model_reachable()
        if not online and self.notebook:
            # Don't wait on embeddings from a PC that isn't there: keyword search for a minute.
            self.notebook._embed_off_until = max(self.notebook._embed_off_until, time.monotonic() + 60)
        messages = await self.prepare_messages(text, session, channel)
        if self._turn is not None:
            self._turn.setdefault("steps", []).append(("notes and lessons", time.monotonic() - t0))
        if log_user:  # (catching up on kept messages: they're already in the conversation)
            self.memory.log(session, "user", said)
        note = None if shortcut else await self._answer_approval(text, session, ctx, voice_approval)
        if note:  # a yes or no to an action: the outcome is said straight from what happened
            self.memory.log(session, "assistant", note)
            return note
        if not note:
            from .intents import fast_reply, wants_briefing
            from .voices import voice_command

            voice = voice_command(self, text, session, people_audio())   # learning voices: never the model's call
            if voice:
                log.info("Voice command: %r", voice)
                self.memory.log(session, "tool", f"quick_command() -> {voice}")
                self.memory.log(session, "assistant", voice)
                return voice
            # A lesson about this kind of message means the model answers, so it can follow it.
            taught = self._lesson_applies
            quick = None if taught else fast_reply(text, self.settings, self.memory)
            if quick:  # exact commands (the time, list adds, tracker logs) are answered directly
                log.info("Answered without the model: %r", quick)
                self.memory.log(session, "tool", f"quick_command() -> {quick}")
                self.memory.log(session, "assistant", quick)
                return quick
            from .direct import direct_reply

            quick = None if taught else await direct_reply(self, text, session)
            if quick:  # common questions (weather, schedule, security...) answered from Jarvis's own data
                log.info("Answered without the model: %r", quick)
                self.memory.log(session, "tool", f"quick_command() -> {quick}")
                self.memory.log(session, "assistant", quick)
                return quick
            if not online:  # it needs the model, and the model isn't there: keep it for when it's back
                self.hold_for_model(said, session)
                reply = (f"I can't reach my thinking model on your PC right now, {people_address(self.settings)}, so I've "
                         "kept that and I'll take care of it as soon as it's back.")
                log.warning("Model at %s isn't reachable; kept the message for later", self.settings.llm_base_url)
                self.memory.log(session, "assistant", reply)
                return reply
            from .intents import is_good_morning

            # "Give me my briefing" any time; "good morning" once a morning.
            if self.briefing and (wants_briefing(text) or
                                  (is_good_morning(text) and not self.briefing.given_recently())):
                from .briefing import REUSE_HOURS

                age = self.briefing.outside_age()
                if notify and (age is None or age > timedelta(hours=REUSE_HOURS)):  # only when it must read every site
                    await notify(f"Good morning, {people_address(self.settings)}. One moment while I gather everything.")
                material = await self.briefing.material()
                self.briefing.given()
                return await self._briefing_in_parts(messages[0], material, session, notify)

        kwargs = {}
        extra = {**self.settings.llm_extra_body, **self.profile.get("think_off", {})}
        if extra:
            kwargs["extra_body"] = extra
        schemas = self.registry.schemas()
        if schemas:
            kwargs["tools"] = schemas

        switch = self.profile.get("method", "unknown")
        if not self.profile.get("think_off") and not str(switch).startswith(("off by default", "none needed")):
            log.info("No think-off switch is saved for %s (profile: %s); run 'jarvis check' to find one",
                     self.settings.llm_model, switch)

        reply = ""
        tools_used = 0
        acted = False  # a tool that changes something ran and was confirmed
        # Did they ask for something to be done? ("unlock the front door", or "yes" to "shall I…?")
        said = text.strip()
        prev = self.memory.recent_messages(session, 2) if hasattr(self.memory, "recent_messages") else []
        last_jarvis = next((m["content"] for m in reversed(prev) if m["role"] == "assistant"), "") if prev else ""
        wants_action = bool(_COMMAND.search(said) or (yes_or_no(said) == "yes" and _DO_ASK.search(last_jarvis or "")))
        asked_ok = False   # a tool asked the user for approval this turn
        done_checked = confirm_checked = False
        nudged = False
        voiced = False
        checked = False
        # A briefing is long and full of news: allow it time to finish, and don't run it through
        # the format/promise checks (headlines like "the store is closing" aren't claims of action,
        # and each re-ask would mean generating the whole briefing again).
        long_turn = bool(self._max_tokens)
        if long_turn:
            nudged = voiced = checked = True
        client = self.client
        if long_turn and hasattr(client, "with_options"):
            client = client.with_options(timeout=max(self.settings.llm_timeout, self.settings.llm_think_timeout))
        for _round in range(self.settings.max_tool_rounds + 1):
            started = time.monotonic()
            resp = await client.chat.completions.create(
                model=self.settings.llm_model,
                messages=messages,
                temperature=self.settings.llm_temperature,
                max_tokens=self._max_tokens or self.settings.llm_max_tokens,
                **kwargs,
            )
            self._check_truncation(resp, messages, kwargs.get("tools"))
            if self.settings.llm_trace:
                from .trace import record

                record(self.settings.data_dir / "llm-trace.jsonl", session, _round + 1, messages,
                       kwargs.get("tools"), resp, time.monotonic() - started,
                       max_tokens=self._max_tokens or self.settings.llm_max_tokens)
            msg = resp.choices[0].message
            usage = getattr(resp, "usage", None)
            thought, think_tokens = thinking_used(msg, usage)
            secs = time.monotonic() - started
            self._turn["model"].append((secs, getattr(usage, "prompt_tokens", None)))
            details = getattr(usage, "prompt_tokens_details", None) if usage else None
            cached = getattr(details, "cached_tokens", None) if details else None
            log.info("Model call %d: %.1f s, %s prompt tokens (%s reused), %s reply tokens, thinking %s "
                     "(switch sent: %s)",
                     _round + 1, secs, getattr(usage, "prompt_tokens", "?"),
                     cached if cached is not None else "server didn't say",
                     getattr(usage, "completion_tokens", "?"),
                     (f"ON, {think_tokens} tokens" if think_tokens else "ON") if thought else "off",
                     json.dumps(extra) if extra else "none")
            if thought:
                log.warning("The model thought on a normal turn, so the think-off switch isn't working. "
                            "Run 'jarvis check' to find one that does.")
            tool_calls = getattr(msg, "tool_calls", None) or []

            if not tool_calls:
                reply = clean_reply(msg.content)
                if reply and channel == "voice" and not voiced and _LISTY.search(reply) \
                        and _round < self.settings.max_tool_rounds:
                    log.info("Spoken reply had lists/markdown; asking for plain speech")
                    voiced = True
                    messages.append({"role": "assistant", "content": reply})
                    messages.append({"role": "user", "content": VOICE_NUDGE})
                    continue
                if reply and not tools_used and not checked and _DENIAL.search(reply) \
                        and _round < self.settings.max_tool_rounds:
                    log.info("Reply said something isn't saved without checking; asking the model to check")
                    checked = True
                    messages.append({"role": "assistant", "content": reply})
                    messages.append({"role": "user", "content": DENIAL_NUDGE})
                    self.memory.log(session, "tool", f"[promise check] {reply}")
                    continue
                if reply and not asked_ok and not confirm_checked and _FAKE_CONFIRM.search(reply) \
                        and _round < self.settings.max_tool_rounds:
                    log.info("Reply asked for a yes without a real approval; asking the model to call the tool")
                    confirm_checked = True
                    messages.append({"role": "assistant", "content": reply})
                    messages.append({"role": "user", "content": CONFIRM_NUDGE})
                    continue
                if reply and not acted and not asked_ok and (
                        _DONE_CLAIM.search(reply) or (wants_action and not _NOT_DONE.search(reply))):
                    if not done_checked and _round < self.settings.max_tool_rounds:
                        log.warning("Reply claimed an action that didn't run; asking the model to do it or correct itself")
                        done_checked = True
                        messages.append({"role": "assistant", "content": reply})
                        messages.append({"role": "user", "content": DONE_NUDGE})
                        self.memory.log(session, "tool", f"[action check] {reply}")
                        continue
                    # Still claiming it after being told: never send a false "done".
                    log.warning("Reply still claimed an action that didn't run; replacing it: %r", reply)
                    self.memory.log(session, "tool", f"[action check] withheld: {reply}")
                    reply = _withheld(reply, people_address(self.settings))
                    break
                if reply and not tools_used and not nudged and _PROMISE.search(reply) \
                        and _round < self.settings.max_tool_rounds \
                        and not (_ALREADY.search(reply) and self._acted_recently(session)):
                    log.info("Reply promised an action without a tool call; asking the model to follow through")
                    nudged = True
                    messages.append({"role": "assistant", "content": reply})
                    messages.append({"role": "user", "content": PROMISE_NUDGE})
                    self.memory.log(session, "tool", f"[promise check] {reply}")
                    continue
                if not reply and getattr(msg, "reasoning_content", None):
                    log.warning(
                        "The model spent its whole reply on hidden thinking. Turn thinking off "
                        "for this model in LM Studio, or raise LLM_MAX_TOKENS."
                    )
                elif not reply:
                    log.warning("The model's reply was empty (finish reason: %s)",
                                getattr(resp.choices[0], "finish_reason", "?"))
                break

            if _round == self.settings.max_tool_rounds:
                reply = "I'm going round in circles on that one. Could you put it another way?"
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [_tool_call_to_dict(tc) for tc in tool_calls],
                }
            )
            for tc in tool_calls:
                tools_used += 1
                before = self.awaiting.get(session)
                result = await self._run_tool(tc.function.name, tc.function.arguments, ctx)
                if self.awaiting.get(session) is not before and self.awaiting.get(session):
                    asked_ok = True  # this call is waiting on the user's yes
                elif tc.function.name not in READ_ONLY and not _FAILED.search(result[:300]) and (
                        "NOT confirmed" not in result or "Done and confirmed" in result):
                    acted = True
                taught = self._taught_about(tc.function.arguments)
                if taught:
                    result += "\n\n" + taught
                self.memory.log(session, "tool", f"{tc.function.name}({tc.function.arguments}) -> {result}")
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

        if not reply:
            reply = "Sorry, I lost my train of thought. Could you say that again?"
        self.memory.log(session, "assistant", reply)
        return reply
