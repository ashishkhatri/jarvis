"""Fast answers for simple requests, without the language model.

The usual design for voice assistants (Home Assistant's "prefer handling commands locally",
Alexa, Google): match common, unambiguous requests with patterns and answer them directly,
and send everything else to the model. It's instant and can't get the answer wrong.

Only exact, simple phrasings are matched; anything with more to it ("what time is my
dentist?") still goes to the model.
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

_FILLER = r"(?:(?:hey|ok|okay|so|um|uh|and|but|well|jarvis)[,.]? +)*"
_PLEASE = r"(?:,? (?:please|now|right now|then|jarvis|sir))*[?.! ]*"


def _pattern(core: str) -> re.Pattern:
    return re.compile(rf"^{_FILLER}{core}{_PLEASE}$", re.IGNORECASE)


TIME = _pattern(r"(?:what(?:'s| is) the time|what time is it|(?:do you know |can you tell me )?what time it is|"
                r"(?:tell me )?the time|time(?: check)?)")
DATE = _pattern(r"(?:what(?:'s| is) (?:the date|today's date|the date today)|what day is (?:it|today)|"
                r"what(?:'s| is) today|(?:tell me )?(?:the|today's) date)")


def clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def fast_reply(text: str, settings, now: datetime | None = None) -> str | None:
    """The answer to a simple request, or None if the model should handle it."""
    t = " ".join(text.strip().split())
    now = now or datetime.now(ZoneInfo(settings.timezone))
    name = settings.user_name
    if TIME.match(t):
        return f"It's {clock(now)}, {name}."
    if DATE.match(t):
        return f"It's {now.strftime('%A')}, {now.strftime('%B')} {_nth(now.day)}, {name}."
    return None
