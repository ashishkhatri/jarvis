"""A few exact commands answered straight from the database, without the language model.

Only short, unambiguous commands where speed matters and wording doesn't:
- the time and the date
- adding to, ticking off and removing from a list ("add milk to the shopping list")
- logging a tracker ("I gave Cimi her medicine")

Common questions that need data first (the weather, the schedule, house security) are in
direct.py. Anything with more to it ("I gave Cimi her medicine at 3", with no AM or PM; "add
the dentist to my calendar") goes to the model.

wants_briefing() spots a request for the morning briefing, which the model then gives.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .people import address

_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|um|uh|and|but|well|jarvis|please|alright|right)\b[,.!]?\s*)+", re.I)
_ASK = re.compile(r"^(?:(?:can|could|would|will) you (?:please )?|please )", re.I)
_TAIL = re.compile(r"(?:,?\s+(?:please|now|right now|then|jarvis|sir|for me|thanks|thank you))+$", re.I)


def _core(text: str) -> str:
    """The request without greetings, 'can you', 'please' and punctuation at the ends."""
    t = " ".join(text.strip().split()).replace("’", "'")
    while True:
        before = t
        t = t.strip(" ?.!,")
        t = _LEAD.sub("", t)
        t = _ASK.sub("", t)
        t = _TAIL.sub("", t)
        if t == before:
            return t


def _c(core: str) -> re.Pattern:
    return re.compile(rf"^(?:{core})$", re.IGNORECASE)


def clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _and(parts: list[str]) -> str:
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


# --- time and date --------------------------------------------------------------
TIME = _c(r"what(?:'s| is) the time|what time is it|(?:do you know |tell me )?what time it is|"
          r"(?:tell me )?the time|time(?: check)?")
DATE = _c(r"what(?:'s| is) (?:the date|today's date|the date today)|what day is (?:it|today)|"
          r"what(?:'s| is) today|(?:tell me )?(?:the|today's) date")

# --- briefing -------------------------------------------------------------------
BRIEFING = _c(r"(?:give me |read me |tell me |let's (?:have|hear) |what's |what is |play |run |do )?"
              r"(?:my |the |today's |this morning's )?(?:morning )?(?:briefing|brief|rundown|daily brief(?:ing)?)"
              r"(?: for today| for (?:this )?morning| now)?|"
              r"(?:brief me|catch me up)(?: on (?:today|my day|the day))?")


GOOD_MORNING = _c(r"(?:good )?morning(?: to you| sunshine| everyone| all)?|top of the morning|"
                  r"(?:rise and shine|wake up)(?: jarvis)?")


def wants_briefing(text: str) -> bool:
    return bool(BRIEFING.match(_core(text)))


def is_good_morning(text: str) -> bool:
    return bool(GOOD_MORNING.match(_core(text)))


# --- lists ----------------------------------------------------------------------
NOT_LISTS = {"calendar", "my calendar", "the calendar", "schedule", "agenda", "reminders", "reminder", "memory",
             "notes", "contacts", "tracker", "trackers", "promises", "my", "the", "our", "a", "list", ""}
_L = r"(?:the |my |our )?(?P<list>[\w' -]+?)"
LIST_ADD = _c(rf"(?:add|put) (?P<items>.+?) (?:to|on|onto) {_L}(?P<word> list)?")
# "add milk and eggs", "add milk to my list": no list named, so the default list
LIST_ADD_DEFAULT = _c(r"(?:add|put) (?P<items>.+?)(?: (?:to|on|onto) (?:my|the|our) list)?")
# ...but not when it's clearly about something else
_NOT_GROCERIES = re.compile(r"\b(?:reminder|remind|event|appointment|meeting|calendar|note|alarm|timer|tracker|"
                            r"promise|list|today|tonight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|"
                            r"friday|saturday|sunday|morning|afternoon|evening|week|month|at|on|for|every|"
                            r"that|to|from|in|by|minutes?|hours?|days?|it|this|them|those|these|one|something|"
                            r"anything|everything|more|up)\b", re.I)
LIST_TICK = [
    _c(rf"(?:check|tick|cross|mark) (?P<items>.+?) off {_L}(?: list)?"),
    _c(rf"(?:check|tick|cross) off (?P<items>.+?) (?:on|from) {_L}(?: list)?"),
]
LIST_REMOVE = _c(rf"(?:remove|delete|take) (?P<items>.+?) (?:off of|off|from|out of) {_L}(?: list)?")


def _split_items(text: str) -> list[str]:
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", text.strip())
    return [re.sub(r"^(?:some|a|an|more)\s+", "", p, flags=re.I).strip() for p in parts if p.strip()]


def _list_name(raw: str) -> str:
    return raw.strip().removesuffix(" list").strip()


def _your(lst) -> str:
    return f"your {lst['name'].lower()} list"


def _list_add(memory, settings, raw_items: str, raw_list: str, said_list: bool) -> str | None:
    from .lists import add_items, create_list, find_list

    lname = _list_name(raw_list)
    if lname.lower() in NOT_LISTS:
        return None
    lst = find_list(memory, lname)
    if lst is None and not said_list:
        return None  # "add the dentist to Tuesday" isn't about a list
    items = _split_items(raw_items)
    if not items:
        return None
    new = lst is None
    if new:
        create_list(memory, lname)
        lst = find_list(memory, lname)
    added = add_items(memory, lst["id"], items)
    name = address(settings)
    if new:
        return f"Started {_your(lst)} with {_and(added)}, {name}."
    if not added:
        return f"{_and(items).capitalize()} {'is' if len(items) == 1 else 'are'} already on {_your(lst)}, {name}."
    already = [i for i in items if i not in added]
    extra = f" {_and(already).capitalize()} {'was' if len(already) == 1 else 'were'} already on it." if already else ""
    return f"Added {_and(added)} to {_your(lst)}, {name}.{extra}"


def _default_list(memory):
    """The list 'add milk' means: the only list, else the shopping or grocery list, else a new Shopping list."""
    from .lists import all_lists, find_list

    lists = all_lists(memory)
    if len(lists) == 1:
        return lists[0]["name"]
    for name in ("shopping", "groceries", "grocery"):
        if find_list(memory, name):
            return name
    return "shopping"


def _list_change(memory, settings, raw_items: str, raw_list: str, remove: bool) -> str | None:
    from .lists import _match_items, find_list

    lname = _list_name(raw_list)
    if lname.lower() in NOT_LISTS:
        return None
    lst = find_list(memory, lname)
    if lst is None:
        return None
    done, missing = [], []
    for word in _split_items(raw_items):
        hits = [r for r in _match_items(memory, lst["id"], word) if remove or not r["done"]]
        if not hits:
            missing.append(word)
            continue
        if remove:
            memory._exec("DELETE FROM list_items WHERE id=?", (hits[0]["id"],))
        else:
            memory._exec("UPDATE list_items SET done=1 WHERE id=?", (hits[0]["id"],))
        done.append(hits[0]["text"])
    name = address(settings)
    if not done:
        return f"I couldn't find {_and(missing)} on {_your(lst)}, {name}."
    out = f"{'Took' if remove else 'Ticked'} {_and(done)} off {_your(lst)}, {name}."
    if missing:
        out += f" {_and(missing).capitalize()} wasn't on it."
    return out


# --- trackers -------------------------------------------------------------------
_GRAMMAR = set("""i we you she he they it me my our your her his their its the a an to for of on and
just already now please""".split())
_DOING = set("""gave give fed did done changed replaced watered cleaned took taken logged finished had got
completed been is was are were has""".split())
_GENERIC = {"dose", "medicine", "medication", "med", "pill", "treatment", "shot"}

LOG_TRACKER = re.compile(r"^(?:(?:i|we|she|he|they)\s+)?(?:(?:just|actually|already|also)\s+)?(?:gave|fed|did|changed|replaced|watered|cleaned|"
                         r"took|logged|finished|completed)\b|^\w+(?:'s)?\s+(?:(?:just|actually|already)\s+)?(?:got|had|took)\b|"
                         r"\b(?:is|was|has been|are|were) (?:done|given|changed|fed|watered|taken|finished)$", re.I)
# "I didn't give...", "I'll give... later", "...at 3" and "...an hour ago" go to the model.
NEGATED = re.compile(r"\b(?:not|never|\w+n't|forgot|forget|should|need|needs|going to|gonna|will|'ll|"
                     r"about to|later|tonight|tomorrow|at|ago|before|after|yesterday|when|did i|have i)\b", re.I)


def _stem(w: str) -> str:
    w = w.lower().replace("'s", "").strip("'")
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[A-Za-z0-9']+", text)]


_FILLER = {"actually", "already", "also", "just", "like", "around", "about", "now", "okay", "ok", "so"}


def _sound(word: str) -> str:
    """A rough sound-alike key, so a misheard 'Simmy' or 'Simi' still finds 'Cimi'."""
    w = re.sub(r"'s$|[^a-z]", "", word.lower())
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = w.replace("ph", "f").replace("c", "k").replace("z", "s")
    w = w[0] + re.sub(r"[aeiouyhw]", "", w[1:]) if w else w
    return re.sub(r"(.)\1+", r"\1", w)


def _tracker_for(memory, text: str):
    """The one tracker the words name, or None. Every remaining word has to be part of its name
    (or sound like part of it: speech recognition spells names however it likes)."""
    from .trackers import all_trackers

    words = [w for w in _words(text) if w not in _GRAMMAR and w not in _DOING and w not in _FILLER]
    if not words:
        return None
    best, best_score, tie = None, 0, False
    for t in all_trackers(memory):
        name = set(_words(t["name"]))
        sounds = {_sound(n) for n in name if len(n) >= 4}
        def hit(w):
            return w in name or (len(w) >= 4 and _sound(w) in sounds)
        if any(not hit(w) and w not in _GENERIC for w in words):
            continue
        score = sum(1 for w in words if hit(w))
        if score > best_score:
            best, best_score, tie = t, score, False
        elif score == best_score and score:
            tie = True
    return best if best_score and not tie else None


_AT = re.compile(r"\s+at (?:like |around |about |roughly )?(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?"
                 r"(?:\s*(?P<half>[ap]\.?\s?m\.?|o'?clock))?"
                 r"(?:\s+(?P<part>tonight|this morning|this afternoon|this evening|today))?$", re.I)


def _when_said(m: re.Match, now: datetime) -> datetime | None:
    """'at 8:30 tonight' -> the most recent 8:30 PM that has already happened (within 18 hours)."""
    h, mins = int(m["h"]), int(m["m"] or 0)
    if h > 23 or mins > 59:
        return None
    half = (m["half"] or "").lower().replace(".", "").replace(" ", "")
    part = (m["part"] or "").lower()
    if not (m["m"] or half or part):
        return None  # a bare "at 3": morning or afternoon? the model asks
    if half in ("am", "pm"):
        if h > 12:
            return None
        hours = [h % 12 + (12 if half == "pm" else 0)]
    elif part in ("tonight", "this evening", "this afternoon"):
        hours = [h % 12 + 12]
    elif part == "this morning":
        hours = [h % 12]
    else:
        hours = [h] if h > 12 or h == 0 else [h % 12, h % 12 + 12]
    candidates = [datetime.combine((now - timedelta(days=d)).date(), datetime.min.time(), now.tzinfo)
                  .replace(hour=hh, minute=mins) for d in (0, 1) for hh in hours]
    past = [c for c in candidates if c <= now and now - c <= timedelta(hours=18)]
    return max(past) if past else None


def _tracker_log(memory, settings, core: str, tz, now: datetime) -> str | None:
    from .trackers import _clock, record, spoken_status

    at = _AT.search(core)
    when = None
    if at:  # "I gave Cimi her medicine at 8:30": logged at that time, not now
        when = _when_said(at, now)
        if when is None:
            return None
        core = core[:at.start()]
    if not LOG_TRACKER.search(core) or NEGATED.search(core):
        return None
    t = _tracker_for(memory, core)
    if t is None:
        return None
    early = record(memory, t, (when or now).astimezone(ZoneInfo("UTC")))
    t = memory._query("SELECT * FROM trackers WHERE id=?", (t["id"],))[0]
    status = spoken_status(memory, t, tz)
    nxt = status.split(". ", 1)[1] if ". " in status else ""
    out = f"Logged {t['name']} at {clock(when or now)}, {address(settings)}."
    if early:
        out += f" Careful, that was early: the next one wasn't allowed until {_clock(early, tz)}."
    return f"{out} {nxt}".strip()


# --- entry point ----------------------------------------------------------------
# "Take this down: L-4732", "make a note that the plumber comes Friday"
NOTE = _c(r"(?:take (?:this|that) down|take (?:a |this )?note(?: of (?:this|that))?|make a note(?: of (?:this|that))?|note to self|"
          r"note (?:this|that)(?: down)?|write (?:this|that) down|jot (?:this|that) down|note)"
          r"(?:\s*[:,.]\s*|\s+that\s+|\s+)(?P<text>\S.*)")

# "Remind me in 20 minutes to eat", "remind me to call mom at 5:30 PM", "remind me at 3 PM to..."
_N = r"(?P<n>\d+|a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|forty five|forty-five|half an?)"
_UNIT = r"(?P<unit>minutes?|mins?|hours?|hrs?)"
_CLOCK = (r"(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*(?P<half>[ap]\.?\s?m\.?)?"
          r"(?:\s+(?P<part>tonight|this evening|this afternoon|this morning|tomorrow(?: morning| afternoon| evening| night)?))?")
REMIND_IN = [_c(rf"remind me in {_N} {_UNIT} to (?P<what>.+)"), _c(rf"remind me to (?P<what>.+?) in {_N} {_UNIT}")]
REMIND_AT = [_c(rf"remind me at {_CLOCK} to (?P<what>.+)"), _c(rf"remind me to (?P<what>.+?) at {_CLOCK}")]
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15,
          "twenty": 20, "thirty": 30, "forty five": 45, "forty-five": 45}


def _in_minutes(m: re.Match) -> float | None:
    n = m["n"].lower()
    if n.startswith("half"):
        amount = 0.5
    else:
        amount = int(n) if n.isdigit() else _WORDS.get(n)
    if not amount:
        return None
    return amount * (60 if m["unit"].lower().startswith("h") else 1)


def _at_time(m: re.Match, now: datetime) -> datetime | None:
    """The next time it's h:mm, from "at 5:30 PM", "at 7 tomorrow morning". A bare "at 3"
    (morning or afternoon?) is left to the model."""
    h, mins = int(m["h"]), int(m["m"] or 0)
    half = (m["half"] or "").lower().replace(".", "").replace(" ", "")
    part = (m["part"] or "").lower()
    if h > 23 or mins > 59 or (half and h > 12):
        return None
    if half:
        h = h % 12 + (12 if half == "pm" else 0)
    elif any(w in part for w in ("tonight", "evening", "afternoon", "night")):
        h = h % 12 + 12
    elif "morning" in part:
        h = h % 12
    elif h <= 12 and not m["m"]:
        return None
    elif h < 12 and m["m"]:  # "at 5:30": the next 5:30, morning or evening
        options = [now.replace(hour=hh, minute=mins, second=0, microsecond=0) for hh in (h, h + 12)]
        future = [o for o in options if o > now]
        return min(future) if future else options[0] + timedelta(days=1)
    when = now.replace(hour=h, minute=mins, second=0, microsecond=0)
    if part.startswith("tomorrow") or when <= now:
        when += timedelta(days=1)
    return when


_REPEATS = re.compile(r"\b(?:every|each|daily|weekly|monthly|weekdays?|weekends?|repeat|always|other day)\b", re.I)


_TO_YOU = {"i": "you", "me": "you", "my": "your", "mine": "yours", "myself": "yourself", "i'm": "you're",
           "i've": "you've", "i'll": "you'll", "i'd": "you'd", "im": "you're", "am": "are", "was": "were"}
_FIRST = re.compile(r"\b(i'm|i've|i'll|i'd|im|myself|mine|my|me|i)\b(\s+(?:am|was)\b)?", re.I)


def to_you(text: str) -> str:
    """The user's words turned round to be said back to them: 'pick up my wife' -> 'pick up your
    wife', 'I need to call Sam' -> 'you need to call Sam'. Reminders are read aloud by Jarvis, and
    'my wife' in his mouth is his."""
    def swap(m: re.Match) -> str:
        word = _TO_YOU[m[1].lower()]
        if m[1][0].isupper() and m.start() == 0:
            word = word.capitalize()
        verb = m[2]
        if verb:
            verb = verb.replace(verb.strip(), _TO_YOU[verb.strip().lower()])
        return word + (verb or "")
    return _FIRST.sub(swap, text)


def _remind(memory, settings, what: str, when: datetime, tz, now: datetime) -> str | None:
    from datetime import timezone as _tz

    from .trackers import _clock

    what = re.sub(r"^(?:that i (?:need|have) to|that i should|that|about) ", "", what.strip(), flags=re.I)
    if not what or when <= now or _REPEATS.search(what):   # repeating ones are routines: the model
        return None
    what = to_you(what)
    memory.add_reminder(when.astimezone(_tz.utc).isoformat(timespec="seconds"), what)
    return f"I'll remind you at {_clock(when.astimezone(_tz.utc), tz)} to {what}, {address(settings)}."


def fast_reply(text: str, settings, memory=None, now: datetime | None = None) -> str | None:
    """The answer to an exact command, or None if the model should handle it."""
    core = _core(text)
    tz = ZoneInfo(settings.timezone)
    now = (now or datetime.now(tz)).astimezone(tz)
    name = address(settings)
    if TIME.match(core):
        return f"It's {clock(now)}, {name}."
    if DATE.match(core):
        return f"It's {now.strftime('%A')}, {now.strftime('%B')} {_nth(now.day)}, {name}."
    if memory is None:
        return None

    m = LIST_ADD.match(core)
    if m:
        reply = _list_add(memory, settings, m["items"], m["list"], bool(m["word"]))
        if reply:
            return reply
    m = LIST_ADD_DEFAULT.match(core)
    if m and not _NOT_GROCERIES.search(m["items"]) and len(m["items"].split()) <= 8:
        reply = _list_add(memory, settings, m["items"], _default_list(memory), said_list=True)
        if reply:
            return reply
    for pat in LIST_TICK:
        m = pat.match(core)
        if m:
            reply = _list_change(memory, settings, m["items"], m["list"], remove=False)
            if reply:
                return reply
    m = LIST_REMOVE.match(core)
    if m:
        reply = _list_change(memory, settings, m["items"], m["list"], remove=True)
        if reply:
            return reply
    m = NOTE.match(core)
    if m and len(m["text"]) <= 300:
        memory.add_note(m["text"].strip())
        return f"Noted, {name}: {m['text'].strip().rstrip('.')}."
    for pat in REMIND_IN:
        m = pat.match(core)
        if m and (minutes := _in_minutes(m)):
            reply = _remind(memory, settings, m["what"], now + timedelta(minutes=minutes), tz, now)
            if reply:
                return reply
    for pat in REMIND_AT:
        m = pat.match(core)
        if m and (when := _at_time(m, now)):
            reply = _remind(memory, settings, m["what"], when, tz, now)
            if reply:
                return reply
    return _tracker_log(memory, settings, core, tz, now)
