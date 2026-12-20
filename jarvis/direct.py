"""Common questions answered straight from Jarvis's own data, without the language model.

These are the questions that, going by the user's history, come up again and again and have
one right answer that's already in hand: the weather, what's on today or tomorrow, whether the
house is secure, when a medicine is next due, what's on a list, and "thank you" or a bare
"hey Jarvis". Each answer is built from the same data the model's tools would fetch, so it's
the same answer, in a second or less instead of several.

Anything with more to it (a different day, a judgement, "should I bring a jacket?", a
follow-up to something just discussed) doesn't match and goes to the model as before.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .intents import _and, _c, _core, clock
from .people import address

log = logging.getLogger(__name__)

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# --- what's said ------------------------------------------------------------------
THANKS = _c(r"(?:thank you|thanks|thank you very much|thanks a lot|thank you so much|cheers|much appreciated|"
            r"perfect,? thank you|great,? thank you|okay,? thank you|ok,? thanks?|awesome,? thanks?)"
            r"(?: jarvis)?")
WEATHER = _c(r"(?:what(?:'s| is) |how(?:'s| is) |tell me |give me |check )?(?:the |today's )?"
             r"(?:weather|forecast|weather forecast)(?: (?:like|looking like|gonna be like|going to be like))?"
             r"(?: (?:today|right now|now|outside|out there|here|this morning|this afternoon|tonight))?|"
             r"what(?:'s| is) it like (?:outside|out there)|"
             r"what(?:'s| is) the temperature(?: (?:outside|right now|now|today))?|how (?:hot|cold|warm) is it(?: outside)?")
WEATHER_TOMORROW = _c(r"(?:what(?:'s| is) |how(?:'s| is) |tell me )?(?:the )?(?:weather|forecast)"
                      r"(?: (?:like|looking like|gonna be like|going to be like))? (?:for )?tomorrow|"
                      r"what(?:'s| is) tomorrow(?:'s)? (?:weather|forecast)(?: like)?")
RAIN = _c(r"(?:is it|will it|is it going to|is it gonna|are we going to get|do i need an umbrella)"
          r"(?: rain(?:ing)?)?(?: (?P<when>today|tomorrow|tonight))?")
SCHEDULE = _c(r"(?:what(?:'s| is| does) |tell me |give me |read me |show me |how does )?(?:on )?(?:my |the )?"
              r"(?:schedule|calendar|agenda|day)(?: (?:look|looks|looking))?(?: like)?(?: (?:for|on))?"
              r"(?: (?P<when>today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday))?|"
              r"what(?:'s| is| do i have) (?:on |going on |happening |scheduled |planned )?"
              r"(?:for )?(?P<when2>today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
              r"(?:do i have |is there )?anything (?:on |scheduled |on my calendar )?"
              r"(?P<when3>today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)")
SECURE = _c(r"(?:are we |is (?:the |my )?(?:house|home) (?:all )?)(?:secure|locked(?: up)?|safe)(?: or not)?(?: quick)?|"
            r"(?:do a |run a |give me a )?security (?:check|status|report)|"
            r"(?:is|are) (?:everything|all the doors|all the windows|all the doors and windows) "
            r"(?:closed|shut|locked)(?: up)?|"
            r"(?:are )?(?:any|there any) (?:doors|windows|doors or windows) (?:open|unlocked)|"
            r"(?:is )?anything (?:open|unlocked)|"
            r"(?:tell me |check |let me know )?(?:if|whether) (?:the |my )?(?:house|home) is (?:secure|locked(?: up)?|safe)|"
            r"(?:check|run a check on) (?:the |my )?(?:house|home)(?:'s)? security|"
            r"(?:run|do|give me) (?:a |the )?(?:quick )?(?:security|safety) check(?: (?:and|then) (?:tell|let) me(?: know)?)?")
TRACKER_DUE = _c(r"when (?:is|are|can i give|can (?:she|he|they) (?:have|get)|should i give|do i give|"
                 r"is the next|'s the next) (?P<what>.+?)(?:'s)?(?: next)?(?: (?:dose|one))?(?: due| next| again)?")
# "When does Tiger get his medicine next?": the tracker is named by who plus what.
TRACKER_DUE_WHO = _c(r"when (?:does|do|should|can|will) (?P<who>[\w' ]+?) (?:get|have|take|need|be given|be due for) "
                     r"(?:his |her |their |its |the |a |another )?(?P<what>[\w' ]+?)(?: next| again| dose)?")
TRACKER_LAST = _c(r"when did (?:i|we) last (?:give|do|change|feed|water) (?P<what>.+)|"
                  r"when was (?P<what2>.+?) last (?:given|done|changed|fed|watered|logged)")
FRESH = _c(r"(?:let's |can we |please )?(?:start (?:fresh|over|again|a new conversation)|new conversation|"
           r"(?:forget|clear|wipe) (?:this|our|the) (?:conversation|chat)(?: so far)?|clean slate)")
LIST_READ = _c(r"what(?:'s| is| do i have) on (?:my |the |our )?(?P<list>[\w' -]+?) list|"
               r"(?:read|show|tell) me (?:my |the |our )?(?P<list2>[\w' -]+?) list")


async def direct_reply(brain, text: str, session: str) -> str | None:
    """A ready answer for a common question, or None to let the model handle it."""
    core = re.sub(r"\s*[?.!,]+\s*", " ", _core(text)).strip()  # "are we secure or not? Quick." in one piece
    core = re.sub(r"^(when|what|where|how)'s\b", r"\1 is", core, flags=re.IGNORECASE)  # "When's...": speech writes it so
    s = brain.settings
    tz = ZoneInfo(s.timezone)
    now = datetime.now(tz)
    name = address(s)
    low = text.strip().lower()

    if not core and re.search(r"\b(?:hey|hi|hello|jarvis)\b", low):  # just "Hey Jarvis"
        return f"Yes, {name}?"
    if THANKS.match(core) or (not core and re.search(r"\bthank", low)):
        return f"You're welcome, {name}."
    if FRESH.match(core):
        brain.start_fresh()
        return (f"Fresh start, {name}. What we've said so far is out of view now; "
                "your notes, lessons and calendar are untouched.")

    try:
        if WEATHER.match(core):
            return await _weather(brain, name, tomorrow=False)
        if WEATHER_TOMORROW.match(core):
            return await _weather(brain, name, tomorrow=True)
        m = RAIN.match(core)
        if m and "rain" in core.lower() or (m and "umbrella" in core.lower()):
            return await _rain(brain, name, (m["when"] or "today").lower())
        m = SCHEDULE.match(core)
        if m:
            when = (m["when"] or m["when2"] or m["when3"] or "today").lower()
            return _schedule(brain, name, tz, now, when)
        if SECURE.match(core):
            return await _security(brain, name)
        m = TRACKER_DUE.match(core)
        if m:
            return _tracker(brain, tz, m["what"], last=False)
        m = TRACKER_DUE_WHO.match(core)
        if m:
            return _tracker(brain, tz, f"{m['who']} {m['what']}", last=False)
        m = TRACKER_LAST.match(core)
        if m:
            return _tracker(brain, tz, m["what"] or m["what2"], last=True)
        m = LIST_READ.match(core)
        if m:
            return _list(brain, name, (m["list"] or m["list2"]).strip())
    except Exception:  # never let a shortcut break a turn: the model gets it instead
        log.exception("Direct answer failed for %r; handing to the model", text)
    return None


# --- answers ----------------------------------------------------------------------
async def _weather(brain, name: str, tomorrow: bool) -> str | None:
    from .tools.world import describe, forecast

    got = await forecast(brain.memory, brain.settings.timezone)
    if got is None:
        return None  # no home saved: the model asks where they live
    home, data = got
    cur, day = data["current"], data["daily"]
    place = home["label"].split(",")[0]
    if tomorrow:
        return (f"Tomorrow in {place}: {describe(day['weather_code'][1]).lower()}, a high of "
                f"{round(day['temperature_2m_max'][1])}° and a low of {round(day['temperature_2m_min'][1])}°, "
                f"with a {day['precipitation_probability_max'][1]}% chance of rain.")
    t, feels = round(cur["temperature_2m"]), round(cur["apparent_temperature"])
    out = f"It's {t}° and {describe(cur['weather_code']).lower()} in {place} right now"
    out += f", feeling like {feels}°." if abs(feels - t) >= 3 else "."
    out += (f" Today's high is {round(day['temperature_2m_max'][0])}° with a "
            f"{day['precipitation_probability_max'][0]}% chance of rain")
    return out + (", so you might want an umbrella." if day["precipitation_probability_max"][0] >= 50 else ".")


async def _rain(brain, name: str, when: str) -> str | None:
    from .tools.world import forecast

    got = await forecast(brain.memory, brain.settings.timezone)
    if got is None:
        return None
    _, data = got
    i = 1 if when == "tomorrow" else 0
    p = data["daily"]["precipitation_probability_max"][i]
    day = "tomorrow" if i else "today"
    if p >= 60:
        return f"Likely, {name}: a {p}% chance of rain {day}. I'd take an umbrella."
    if p >= 30:
        return f"Possibly: there's a {p}% chance of rain {day}."
    return f"Unlikely, {name}. Only a {p}% chance of rain {day}."


def _day_for(when: str, now: datetime) -> date:
    if when == "today":
        return now.date()
    if when == "tomorrow":
        return now.date() + timedelta(days=1)
    ahead = (DAYS.index(when) - now.weekday()) % 7
    return now.date() + timedelta(days=ahead)  # this coming one; today if it's today


def _schedule(brain, name: str, tz, now: datetime, when: str) -> str:
    from .routines import agenda

    # Just after midnight, "today" still means the day they're living through until they sleep.
    if when == "today" and now.hour < 4:
        now = now - timedelta(hours=now.hour + 1)
    day = _day_for(when, now)
    everything = agenda(brain.memory, tz, day, now.date())
    off = [i for i in everything if i.get("type") == "time off"]
    items = [i for i in everything
             if i.get("type") not in ("morning briefing", "time off") and not i.get("not_happening")]
    label = {0: "today", 1: "tomorrow"}.get((day - now.date()).days, f"on {DAYS[day.weekday()].title()}")
    lead = f"You're off {label} ({off[0]['title']}). " if off else ""
    if not items:
        return f"{lead}Nothing on your calendar {label}, {name}."
    events, reminders = [], []
    for i in items:
        if i["type"] == "event":
            what = i["title"] + (" all day" if i.get("all_day") else f" at {i['start']}")
            events.append(what)
        else:
            reminders.append(f"{i['title']} at {i.get('at') or i.get('start')}")
    parts = [lead.strip()] if lead else []
    if events:
        parts.append(f"{label.capitalize()} you have {_and(events)}.")
    if reminders:
        lead = "And reminders: " if events else f"No events {label}, just reminders: "
        parts.append(lead + _and(reminders) + ".")
    return " ".join(parts)


async def _security(brain, name: str) -> str | None:
    home = getattr(brain, "home", None)
    if not home or not home.enabled:
        return None
    devices = await home.devices()
    openings = [d for d in devices if d["opening"] and d["class"] not in ("motion", "occupancy", "presence")]
    garages = [d for d in devices if d["domain"] == "cover" and (d["class"] in ("garage", "gate")
                                                                 or "garage" in d["name"].lower())]
    locks = [d for d in devices if d["domain"] == "lock"]
    if not (openings or garages or locks):
        return None  # nothing known to check: the model explains
    open_ = [d["name"] for d in openings if d["state"] == "on"] + \
            [d["name"] for d in garages if d["state"] not in ("closed", "unavailable", "unknown")]
    unlocked = [d["name"] for d in locks if d["state"] == "unlocked"]
    unknown = [d["name"] for d in openings + garages + locks if d["state"] in ("unavailable", "unknown")]
    checked = len(openings) + len(garages) + len(locks)
    if not open_ and not unlocked:
        out = f"All secure, {name}: everything I can see is closed" + (" and locked." if locks else ".")
        out += f" That's {checked} {'thing' if checked == 1 else 'things'} checked."
    else:
        bits = []
        if open_:
            bits.append(f"{_and(open_)} {'is' if len(open_) == 1 else 'are'} open")
        if unlocked:
            bits.append(f"{_and(unlocked)} {'is' if len(unlocked) == 1 else 'are'} unlocked")
        out = f"Not quite, {name}: {' and '.join(bits)}. Everything else is closed."
    if unknown:
        out += f" I can't see {_and(unknown)} right now."
    return out


def _tracker(brain, tz, what: str, last: bool) -> str | None:
    from .intents import _tracker_for
    from .trackers import _clock, last_event, spoken_status

    if re.search(r"\b(?:it|that|this|them|her|his|their)\s*$|^(?:it|that|this|them)\b", what.strip()):
        return None  # "when can I give it?": depends on what was just discussed
    what = re.sub(r"\b(?:next|dose|doses|due|again|one)\b", "", what).strip()
    if not what:
        return None  # "when can I give it?": depends on what was just discussed
    t = _tracker_for(brain.memory, what)
    if t is None:
        return None
    if last:
        when = last_event(brain.memory, t)
        return (f"{t['name']} was last logged at {_clock(when, tz)}." if when
                else f"{t['name']} hasn't been logged yet.")
    return spoken_status(brain.memory, t, tz)


def _list(brain, name: str, raw: str) -> str | None:
    from .intents import NOT_LISTS, _list_name

    lname = _list_name(raw)
    if lname.lower() in NOT_LISTS:
        return None
    from .lists import find_list

    lst = find_list(brain.memory, lname)
    if lst is None:
        return None
    items = [r["text"] for r in brain.memory._query(
        "SELECT text FROM list_items WHERE list_id=? AND done=0 ORDER BY id", (lst["id"],))]
    if not items:
        return f"Your {lst['name']} list is empty, {name}."
    return f"On your {lst['name']} list: {_and(items)}."
