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
