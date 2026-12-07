"""Turn written text into what a person would actually say.

The voice model reads characters, so "9:00" comes out "nine zero zero" and "121-110" as
"one hundred twenty-one minus one hundred ten". This rewrites times, dates, years, money,
percentages, temperatures, scores and ranges, ordinals, decimals, phone numbers, versions,
units and symbols into words before the voice sees them. Order matters: the specific
patterns (phone numbers, dates, times) run before the general ones (ranges, plain numbers).
"""

from __future__ import annotations

import re

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
_ORDINAL_WORDS = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
                  "nine": "ninth", "twelve": "twelfth"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
_MONTH_ABBR = {m[:3].lower(): m for m in MONTHS} | {"sept": "September"}


def words(n: int) -> str:
    """121 -> 'one hundred twenty-one'."""
    if n < 0:
        return "minus " + words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " hundred" + (" " + words(n % 100) if n % 100 else "")
    for size, name in _SCALES:
        if n >= size:
            return words(n // size) + " " + name + (" " + words(n % size) if n % size else "")
    return str(n)


def ordinal(n: int) -> str:
    """21 -> 'twenty-first'."""
    w = words(n)
    head, sep, last = w.rpartition("-") if "-" in w.split()[-1] else w.rpartition(" ")
    if last in _ORDINAL_WORDS:
        last = _ORDINAL_WORDS[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return head + sep + last


def score(n: int) -> str:
    """How a score or big round figure is said: 121 -> 'one twenty-one', 105 -> 'one oh five',
    110 -> 'one ten', 100 -> 'one hundred'."""
    if not 100 <= n <= 999:
        return words(n)
    h, r = divmod(n, 100)
    if r == 0:
        return words(n)
    return f"{_ONES[h]} {'oh ' + _ONES[r] if r < 10 else words(r)}"


def year(n: int) -> str:
    """2026 -> 'twenty twenty-six', 2005 -> 'two thousand five', 1900 -> 'nineteen hundred'."""
    if 2000 <= n <= 2009:
        return words(n)
    hi, lo = divmod(n, 100)
    if lo == 0:
        return words(hi) + " hundred"
    return words(hi) + " " + (("oh " + _ONES[lo]) if lo < 10 else words(lo))


def decimal(text: str) -> str:
    """'2.75' -> 'two point seven five'."""
    whole, _, frac = text.replace(",", "").partition(".")
    out = words(int(whole or "0"))
    return out + (" point " + " ".join(_ONES[int(d)] for d in frac) if frac else "")


def number(text: str) -> str:
    """Any written number: '13,302', '2.5', '-4'."""
    t = text.replace(",", "")
    if "." in t:
        return ("minus " if t.startswith("-") else "") + decimal(t.lstrip("-"))
    return words(int(t))


def clock(h: int, m: int, half: str | None) -> str:
    """9:00 -> "nine o'clock", 9:05 -> 'nine oh five', 12:00 PM -> 'noon'."""
    half = (half or "").replace(".", "").replace(" ", "").upper()
    if m == 0 and h == 12 and half == "PM":
        return "noon"
    if m == 0 and h in (0, 12) and half == "AM" or (h == 0 and m == 0 and not half):
        return "midnight"
    if h == 0:
        h = 12
    spoken = words(h) + ("" if m == 0 else " oh " + _ONES[m] if m < 10 else " " + words(m))
    if half:
        return f"{spoken} {half}"
    return f"{spoken} o'clock" if m == 0 else spoken


def _time(m: re.Match) -> str:
    h, mins, half = int(m.group(1)), int(m.group(2)), m.group(3)
    if h > 23 or mins > 59:
        return m.group(0)  # not a time (a ratio, a score)
    if not half and h > 12:  # 21:15 -> nine fifteen PM
        h, half = h - 12, "PM"
    return clock(h, mins, half)


def _decade(m: re.Match) -> str:
    y = int(m.group(1))
    if y % 100 == 0:
        return "two thousands" if y == 2000 else words(y // 100) + " hundreds"
    w = year(y)
    head, _, last = w.rpartition(" ")
    return (head + " " if head else "") + last[:-1] + "ies"  # nineteen ninety -> nineteen nineties


def _money(m: re.Match) -> str:
    amount, scale = m.group(1).replace(",", ""), (m.group(2) or "").lower()
    big = {"k": "thousand", "thousand": "thousand", "m": "million", "mm": "million", "million": "million",
           "b": "billion", "bn": "billion", "billion": "billion", "t": "trillion", "trillion": "trillion"}
    if scale:
        return f"{number(amount)} {big[scale]} dollars"
    dollars, _, cents = amount.partition(".")
    d = int(dollars or "0")
    out = f"{words(d)} dollar{'s' if d != 1 else ''}"
    if cents and int(cents[:2].ljust(2, "0")):
        c = int(cents[:2].ljust(2, "0"))
        out = (out + " and " if d else "") + f"{words(c)} cent{'s' if c != 1 else ''}"
    return out


def _date(month: str, day: str, yr: str | None) -> str:
    out = f"{month} {ordinal(int(day))}"
    return out + (f", {year(int(yr))}" if yr else "")


def _side(n: str) -> str:
    return score(int(n)) if n.isdigit() else number(n)


def _numeric_date(m: re.Match) -> str:
    mo, d, y = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
    if not (1 <= int(mo) <= 12 and 1 <= int(d) <= 31):
        return m.group(0)
    if y and len(y) == 2:
        y = "20" + y
    return _date(MONTHS[int(mo) - 1], d, y)


def _phone(m: re.Match) -> str:
    groups = [g for g in m.groups() if g]
    return ", ".join(" ".join(_ONES[int(d)] for d in g) for g in groups)


_UNITS = {
    "mph": "miles per hour", "km/h": "kilometers per hour", "kph": "kilometers per hour",
    "km": "kilometers", "mi": "miles", "ft": "feet", "cm": "centimeters", "mm": "millimeters",
    "m": "meters", "lbs": "pounds", "lb": "pounds", "oz": "ounces", "kg": "kilograms", "g": "grams",
    "mg": "milligrams", "ml": "milliliters", "l": "liters", "gal": "gallons",
    "kb": "kilobytes", "mb": "megabytes", "gb": "gigabytes", "tb": "terabytes",
    "kwh": "kilowatt hours", "kw": "kilowatts", "w": "watts", "v": "volts",
    "ms": "milliseconds", "hrs": "hours", "hr": "hours", "mins": "minutes", "min": "minutes",
    "sec": "seconds", "secs": "seconds", "fps": "frames per second", "hz": "hertz", "ghz": "gigahertz",
}
_UNIT_RE = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))
_MONTH_RE = r"(?P<mon>" + "|".join(MONTHS) + r"|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?)"
_NUM = r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?"


def _unit(m: re.Match) -> str:
    value, unit = m.group(1), m.group(2)
    name = _UNITS[unit.lower()]
    if value.replace(",", "") in ("1", "1.0"):
        name = {"feet": "foot", "inches": "inch", "miles per hour": "mile per hour"}.get(name, name.rstrip("s"))
    return f"{number(value)} {name}"


RULES: list[tuple[re.Pattern, object]] = [
    # links and emails are never read out
    (re.compile(r"(?:https?://|www\.)\S+?(?=[.,;:!?)]*(?:\s|$))"), "the link"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"), "the email address"),
    # phone numbers: (713) 555-1234, 713-555-1234, 713.555.1234
    (re.compile(r"\(?\b(\d{3})\)?[ .-](\d{3})[ .-](\d{4})\b"), _phone),
    # ISO and numeric dates
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"),
     lambda m: _date(MONTHS[int(m.group(2)) - 1], m.group(3), m.group(1)) if 1 <= int(m.group(2)) <= 12 else m.group(0)),
    (re.compile(r"\b24/7\b"), "twenty-four seven"),
    (re.compile(r"(?<![\d/])\b(1/2|1/3|2/3|1/4|3/4)\b(?!/)"),
     lambda m: {"1/2": "a half", "1/3": "a third", "2/3": "two thirds", "1/4": "a quarter",
                "3/4": "three quarters"}[m.group(1)]),
    (re.compile(r"(?:(?<=\bon )|(?<=\bby )|(?<=until )|(?<=since )|(?<=\bfrom )|(?<=before )|(?<=after )|(?<=\bthe ))"
                r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?\b|\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b"),
     lambda m: _numeric_date(m)),
    # "Dec 14", "December 14th, 2026", "Dec. 14"
    (re.compile(_MONTH_RE + r"\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<yr>\d{4})\b)?"),
     lambda m: _date(_MONTH_ABBR.get(m.group("mon").rstrip(".").lower()[:4] if m.group("mon").lower().startswith("sept")
                                     else m.group("mon").rstrip(".").lower()[:3], m.group("mon")),
                     m.group("day"), m.group("yr"))),
    # "14 December"
    (re.compile(r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"\b(?:,?\s+(?P<yr>\d{4})\b)?"),
     lambda m: "the " + ordinal(int(m.group("day"))) + " of " + _MONTH_ABBR.get(
         m.group("mon").rstrip(".").lower()[:3], m.group("mon")) + (f", {year(int(m.group('yr')))}" if m.group("yr") else "")),
    # times: 9:00, 9:30 PM, 21:15, 9am, 9 p.m.
    # a.m./p.m. -> am/pm, keeping a full stop that also ends the sentence
    (re.compile(r"\b([ap])\.\s?m\.(?=\s+(?!(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b)(?-i:[A-Z])|\s*$)", re.IGNORECASE),
     lambda m: m.group(1) + "m."),
    (re.compile(r"\b([ap])\.\s?m\b\.?", re.IGNORECASE), lambda m: m.group(1) + "m"),
    (re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?(?:\s*([ap]m)\b)?", re.IGNORECASE), lambda m: _time(m)),
    (re.compile(r"\b(\d{1,2})\s?([ap]m)\b", re.IGNORECASE),
     lambda m: clock(int(m.group(1)), 0, m.group(2)) if 1 <= int(m.group(1)) <= 12 else m.group(0)),
    # money
    (re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:\s?(thousand|million|billion|trillion|bn|mm|[kKmMbBtT])\b)?"),
     _money),
    # percentages and temperatures
    (re.compile(r"(" + _NUM + r")\s?%"), lambda m: number(m.group(1)) + " percent"),
    (re.compile(r"(" + _NUM + r")\s?°\s?([FC])?\b"),
     lambda m: number(m.group(1)) + (" degrees" if abs(float(m.group(1).replace(",", ""))) != 1 else " degree")
     + {"F": " Fahrenheit", "C": " Celsius"}.get(m.group(2) or "", "")),
    # versions: 12.1.7 -> "twelve point one point seven"
    (re.compile(r"\b(\d+(?:\.\d+){2,})\b"),
     lambda m: (" dot " if m.group(1).count(".") == 3 else " point ").join(words(int(p)) for p in m.group(1).split("."))),
    # scores and ranges: 121-110, 3–5, 9-5 (not COVID-19, not minus signs after words)
    (re.compile(r"(?<![\w-])(\d+(?:\.\d+)?)\s?[-–—]\s?(\d+(?:\.\d+)?)(?![\w-])"),
     lambda m: f"{_side(m.group(1))} to {_side(m.group(2))}"),
    # units after numbers
    (re.compile(r"(" + _NUM + r")\s?(" + _UNIT_RE + r")\b", re.IGNORECASE), _unit),
    # ordinals: 1st, 22nd, 103rd
    (re.compile(r"\b(\d+)(?:st|nd|rd|th)\b"), lambda m: ordinal(int(m.group(1)))),
    # number signs and symbols
    (re.compile(r"#\s?(\d+)"), lambda m: "number " + words(int(m.group(1)))),
    (re.compile(r"(?<=\d)\s?x\s?(?=\d)"), " by "),
    (re.compile(r"\s&\s"), " and "),
    (re.compile(r"\b(\d+(?:\.\d+)?)/(\d+)\b"), lambda m: f"{number(m.group(1))} out of {number(m.group(2))}"),
    (re.compile(r"(?<=[A-Za-z])/(?=[A-Za-z])"), " or "),
    (re.compile(r"~\s?(?=\d)"), "about "),
    (re.compile(r"\+(?=\d)"), "plus "),
    (re.compile(r"(?<=\d)\+"), " plus"),
    # years standing on their own: 'in 2026', '2026's', not '2026 people' (handled as a number)
    (re.compile(r"(?<![\d$.,])\b(1[1-9]\d\d|20\d\d)\b(?![\d,%°]|\.\d|\s?(?:" + _UNIT_RE + r")\b)(?!\s+(?:people|dollars|"
                r"times|votes|points|yards|miles|feet|users|units|items|copies|jobs|homes|cases|deaths))"),
     lambda m: year(int(m.group(1)))),
    # decades: the 1990s, the '90s
    (re.compile(r"\b((?:1[1-9]|20)\d0)s\b"), _decade),
    # letters run into digits: Q3, PS5, A4 -> "Q three"
    (re.compile(r"\b([A-Z]{1,3})(\d{1,3})\b"), lambda m: f"{m.group(1)} {words(int(m.group(2)))}"),
    # every other number
    (re.compile(r"(?<![\w.])(" + _NUM + r")(?![\w.]*\d)"), lambda m: number(m.group(1))),
]


def spoken(text: str) -> str:
    """The text as it should be said aloud."""
    for pattern, repl in RULES:
        text = pattern.sub(repl, text)
    return re.sub(r"[ \t]{2,}", " ", text)
