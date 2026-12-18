"""Reading email for things to remember; nothing is added until you say yes."""

import asyncio
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from jarvis.mail import MailWatch, parse
from test_core import make


def message(sender, subject, body, html=False):
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = sender, subject, "Wed, 16 Dec 2026 09:12:00 -0600"
    if html:
        m.set_content(body, subtype="html")
    else:
        m.set_content(body)
    return m.as_bytes()


class FakeBox:
    user = "me@gmail.com"

    def __init__(self):
        self.mail, self.calls = [], []

    def new_since(self, last_uid, validity):
        self.calls.append(last_uid)
        if last_uid is None:
            return "v1", len(self.mail), []
        new = [(n, raw) for n, raw in enumerate(self.mail, 1) if n > last_uid]
        return "v1", len(self.mail), new


def test_html_mail_is_read_as_text():
    m = parse(message("Pearland Dental <hi@dental.example>", "Your appointment",
                      "<p>See you <b>Tuesday</b> at 3:00&nbsp;PM</p><script>x()</script>", html=True))
    assert m["sender"] == "Pearland Dental" and m["body"] == "See you Tuesday at 3:00 PM"


def test_new_mail_becomes_approvals_not_entries(tmp_path):
    tz = ZoneInfo("America/Chicago")
    soon = (datetime.now(tz) + timedelta(days=3)).strftime("%Y-%m-%d")
    j, client = make(tmp_path, [
        f'{{"items": [{{"type": "event", "what": "Dentist appointment", "when": "{soon}T15:00", "minutes": 45, '
        f'"location": "Pearland Dental"}}, {{"type": "reminder", "what": "Water bill due", "when": "{soon}"}}]}}',
        '{"items": []}'])
    j.settings.email_user, j.settings.email_password = "me@gmail.com", "app-pass"
    box = FakeBox()
    box.mail = [message("Old <a@b>", "From before", "Already here")]
    w = MailWatch(j, box)
    assert asyncio.run(w.check()) == 0 and client.requests == []      # first look: only new mail from now
    box.mail += [message("Pearland Dental <hi@dental.example>", "Appointment confirmed", "Tue 3 PM"),
                 message("Big Store <ads@x>", "50% off!", "Sale sale sale")]
    assert asyncio.run(w.check()) == 2
    pending = [(a["tool"], a["args"]) for a in j.memory.pending_approvals()]
    assert pending[0][0] == "add_event" and '"Dentist appointment"' in pending[0][1] and '"duration_minutes": 45' in pending[0][1]
    assert pending[1][0] == "set_reminder" and "Water bill due (from Pearland Dental's email)" in pending[1][1]
    assert asyncio.run(w.check()) == 0 and box.calls[-1] == 3          # nothing new: nothing read again


class RecentBox:
    def __init__(self, raws):
        self.raws, self.asked = raws, []

    def recent(self, count, search):
        self.asked.append((count, search))
        return self.raws[:count]


def _ctx(j):
    from jarvis.tools import ToolContext
    return ToolContext(memory=j.memory, settings=j.settings)


def test_read_email_on_request(tmp_path):
    from jarvis.mail import register_mail_tools
    from jarvis.tools import ToolRegistry
    j, _ = make(tmp_path, [])
    j.settings.email_user, j.settings.email_password = "me@gmail.com", "app-pass"
    box = RecentBox([message("Pearland Dental <hi@dental.example>", "Your appointment", "See you Tuesday at 3."),
                     message("Sam <sam@example.com>", "Dinner", "Friday works for me.")])
    reg = ToolRegistry()
    register_mail_tools(reg, j.settings, box)
    out = asyncio.run(reg.get("read_email").run(_ctx(j), {"count": 1}))
    assert box.asked == [(1, "")]
    assert "From Pearland Dental" in out and "Subject: Your appointment" in out and "Tuesday at 3" in out
    assert "Dinner" not in out
    out = asyncio.run(reg.get("read_email").run(_ctx(j), {"search": "from:sam"}))
    assert box.asked[-1] == (5, "from:sam") and "1. From Pearland" in out and "2. From Sam" in out


def test_read_email_says_when_not_set_up(tmp_path):
    from jarvis.mail import register_mail_tools
    from jarvis.tools import ToolRegistry
    j, _ = make(tmp_path, [])
    j.settings.email_user, j.settings.email_password = "", ""
    reg = ToolRegistry()
    register_mail_tools(reg, j.settings)
    assert "isn't set up" in asyncio.run(reg.get("read_email").run(_ctx(j), {}))


def test_when_said_reads_naturally():
    from jarvis.mail import when_said
    tz = ZoneInfo("America/Chicago")
    now = datetime(2026, 12, 16, 18, 0, tzinfo=tz)
    assert when_said("Wed, 16 Dec 2026 09:12:00 -0600", tz, now) == "today at 9:12 AM"
    assert when_said("Tue, 15 Dec 2026 17:00:00 -0600", tz, now) == "yesterday at 5 PM"
    assert when_said("Thu, 03 Dec 2026 08:00:00 -0600", tz, now) == "December 3"


def test_read_email_says_which_days_in_code(tmp_path):
    from jarvis.mail import register_mail_tools, when_said
    from jarvis.tools import ToolRegistry
    from email.utils import format_datetime
    j, _ = make(tmp_path, [])
    j.settings.email_user, j.settings.email_password = "me@gmail.com", "app-pass"
    tz = ZoneInfo(j.settings.timezone)
    now = datetime.now(tz).replace(hour=12, minute=0, second=0, microsecond=0)   # midday: "5 minutes ago" is today

    class Noon(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    import jarvis.mail
    real = jarvis.mail.datetime
    jarvis.mail.datetime = Noon
    def at(dt, subject):
        m = EmailMessage(); m["From"], m["Subject"], m["Date"] = "Google <g@example.com>", subject, format_datetime(dt)
        m.set_content("x"); return m.as_bytes()
    box = RecentBox([at(now - timedelta(minutes=5), "a"), at(now - timedelta(minutes=6), "b"),
                     at(now - timedelta(days=1), "c")])
    reg = ToolRegistry()
    register_mail_tools(reg, j.settings, box)
    try:
        out = asyncio.run(reg.get("read_email").run(_ctx(j), {"count": 3}))
    finally:
        jarvis.mail.datetime = real
    assert out.startswith("3 emails, newest first (2 from today, 1 from yesterday)")


def _found_overnight(tmp_path, items):
    j, client = make(tmp_path, [items])
    j.settings.email_user, j.settings.email_password = "me@gmail.com", "app-pass"
    box = FakeBox()
    w = MailWatch(j, box)
    asyncio.run(w.check())                     # first look
    box.mail.append(message("Ashish Khatri <a@example.com>", "meeting", "Meet Audra"))
    asyncio.run(w.check())
    return j, w


def test_email_finds_are_said_aloud_after_quiet_hours_and_a_yes_answers(tmp_path):
    tz = ZoneInfo("America/Chicago")
    day = (datetime.now(tz) + timedelta(days=3)).strftime("%Y-%m-%d")
    j, w = _found_overnight(tmp_path, f'{{"items": [{{"type": "reminder", "what": "Pay the water bill", "when": "{day}T09:00"}}]}}')
    said = []

    async def say(text):
        said.append(text)

    asyncio.run(w.speak(say, quiet=True))
    assert said == []                                              # overnight: kept for the morning
    asyncio.run(w.speak(say, quiet=False))
    assert len(said) == 1 and said[0].startswith("Pardon me, sir. From Ashish Khatri's email: Pay the water bill, on ")
    assert said[0].endswith("at 9 AM. Shall I remind you then?")
    asyncio.run(w.speak(say, quiet=False))
    assert len(said) == 1                                          # said once
    # a plain yes from any room or the phone answers it
    reply = asyncio.run(j.brain.respond("yes", session="room:office"))
    assert j.memory.pending_approvals() == [] and "fail" not in reply.lower()


def test_email_finds_already_answered_in_the_app_are_not_said(tmp_path):
    tz = ZoneInfo("America/Chicago")
    day = (datetime.now(tz) + timedelta(days=3)).strftime("%Y-%m-%d")
    j, w = _found_overnight(tmp_path, f'{{"items": [{{"type": "reminder", "what": "Pay the water bill", "when": "{day}T09:00"}}]}}')
    j.gate.deny(j.memory.pending_approvals()[0]["id"])
    said = []

    async def say(text):
        said.append(text)

    asyncio.run(w.speak(say, quiet=False))
    assert said == []


def test_approval_push_is_a_sentence():
    from jarvis.notify import approval_sentence
    assert approval_sentence("add_event", {"title": "Meeting with Audra", "start": "2026-12-18T14:00"}) == \
        "Add \u201cMeeting with Audra\u201d to your calendar, Fri Dec 18 at 2 PM?"
    assert approval_sentence("set_reminder", {"when": "2026-12-22T09:00", "text": "Pay the water bill"}) == \
        "Remind you Tue Dec 22 at 9 AM: Pay the water bill?"
