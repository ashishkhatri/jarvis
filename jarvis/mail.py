"""Reading your email for things to remember: appointments, bills due, deliveries, requests.

Read-only over IMAP (Gmail: an app password): Jarvis never sends, deletes or marks anything.
New mail only (from when it's first set up), primary inbox only on Gmail (no promotions or
social). Each new message goes to your own model, which picks out what you'd need a reminder or
a calendar entry for; each one is put to you as an approval ("Add a reminder: ...?") and added
only when you say yes. Nothing is added on its own.

Set in .env:  EMAIL_USER=you@gmail.com
              EMAIL_PASSWORD=<a Google app password, not your Google password>
              (EMAIL_IMAP_HOST=imap.gmail.com, EMAIL_FOLDER=INBOX by default)
"""

from __future__ import annotations

import asyncio
import email
import email.policy
import html
import imaplib
import json
import logging
import re
import time
from datetime import datetime
from email.utils import parseaddr
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

CHECK_EVERY = 5 * 60
PER_CHECK = 10          # messages read per check (a big backlog is caught up over a few checks)
BODY_CHARS = 3000

EXTRACT = (
    "You read one email for the user and pick out anything they'd want a reminder or a calendar "
    "entry for: an appointment or booking (date and time), a bill or payment due, a deadline, a "
    "delivery arriving, something someone asks them to do by a date. Ignore newsletters, ads, "
    "receipts with nothing to do, and anything already in the past. It's now {now} ({tz}).\n"
    "Answer with JSON only:\n"
    '{{"items": [{{"type": "event" or "reminder", "what": "<short, e.g. Dentist appointment with Dr. Lee>", '
    '"when": "YYYY-MM-DDTHH:MM local, or YYYY-MM-DD for a whole day", "minutes": <length for an event, '
    'if known>, "location": "<if any>"}}]}}\n'
    'Use "event" for something they attend, "reminder" for something they need to do or know '
    '(for a bill or deadline: the morning it is due, 9:00). If there is nothing, {{"items": []}}.\n\n'
    "From: {sender}\nDate: {date}\nSubject: {subject}\n\n{body}"
)


def _text(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        body = part.get_content()
    except Exception:
        body = part.get_payload(decode=True).decode("utf-8", "replace") if part.get_payload(decode=True) else ""
    if part.get_content_type() == "text/html":
        body = re.sub(r"(?is)<(script|style).*?</\1>", " ", body)
        body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return re.sub(r"\s+", " ", body).strip()[:BODY_CHARS]


def parse(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(str(msg.get("From", "")))
    return {"sender": name or addr, "address": addr, "subject": str(msg.get("Subject", "")).strip(),
            "date": str(msg.get("Date", "")), "body": _text(msg)}


class Mailbox:
    """The IMAP side (blocking; run in a thread). Read-only: the folder is opened with EXAMINE."""

    def __init__(self, host: str, user: str, password: str, folder: str = "INBOX"):
        self.host, self.user, self.password, self.folder = host, user, password, folder

    def new_since(self, last_uid: int | None, validity: str | None) -> tuple[str, int, list[tuple[int, bytes]]]:
        """(uidvalidity, highest uid, [(uid, message)] after last_uid). With no last_uid (the first
        look, or the mailbox was rebuilt), nothing is returned: only mail from now on is read."""
        box = imaplib.IMAP4_SSL(self.host, timeout=30)
        try:
            box.login(self.user, self.password)
            typ, _ = box.select(self.folder, readonly=True)
            if typ != "OK":
                raise RuntimeError(f"couldn't open {self.folder}")
            uv = (box.response("UIDVALIDITY")[1] or [b""])[0]
            uv = (uv or b"").decode() if isinstance(uv, bytes) else str(uv or "")
            typ, data = box.uid("SEARCH", None, "ALL")
            uids = [int(u) for u in (data[0] or b"").split()]
            top = max(uids, default=0)
            if last_uid is None or (validity and uv and validity != uv):
                return uv, top, []
            wanted = [u for u in uids if u > last_uid]
            if not wanted:
                return uv, top, []
            if "gmail" in self.host:   # primary inbox only: no promotions, social, updates or forums
                typ, data = box.uid("SEARCH", None, "X-GM-RAW", '"category:primary"', f"UID {last_uid + 1}:*")
                primary = {int(u) for u in (data[0] or b"").split()} if typ == "OK" else set(wanted)
                wanted = [u for u in wanted if u in primary]
            out = []
            for uid in wanted[:PER_CHECK]:
                typ, data = box.uid("FETCH", str(uid), "(BODY.PEEK[])")   # PEEK: doesn't mark it read
                for item in data or []:
                    if isinstance(item, tuple) and item[1]:
                        out.append((uid, item[1]))
            # with more than PER_CHECK waiting, stop at the last one read; the rest come next time
            last = wanted[PER_CHECK - 1] if len(wanted) > PER_CHECK else top
            return uv, last, out
        finally:
            try:
                box.logout()
            except Exception:
                pass


class MailWatch:
    def __init__(self, jarvis, mailbox: Mailbox | None = None):
        self.j = jarvis
        s = jarvis.settings
        self.box = mailbox or Mailbox(s.email_imap_host, s.email_user, s.email_password, s.email_folder)
        self._next = 0.0
        self._task: asyncio.Task | None = None

    def tick(self) -> None:
        if (self._task and not self._task.done()) or time.monotonic() < self._next:
            return
        self._next = time.monotonic() + CHECK_EVERY
        self._task = asyncio.ensure_future(self._safe_check())

    async def _safe_check(self) -> None:
        try:
            await self.check()
        except Exception as exc:
            log.warning("Checking email failed: %s", exc)

    async def check(self) -> int:
        """Read new mail; put what it asks for to the user as approvals. Returns how many."""
        mem = self.j.memory
        last = mem.get("mail_last_uid")
        validity = mem.get("mail_uidvalidity")
        if last is not None and not await self.j.brain.model_reachable():
            return 0   # keep it for when the model's back: nothing is marked done
        uv, top, messages = await asyncio.to_thread(
            self.box.new_since, int(last) if last is not None else None, validity)
        if last is None or (validity and uv and validity != uv):
            log.info("Email: watching %s for new mail from now on", self.box.user)
        asked = 0
        for uid, raw in messages:
            try:
                asked += await self._read(parse(raw))
            except Exception:
                log.exception("Email: couldn't read message %s", uid)
        mem.put("mail_last_uid", str(top))
        mem.put("mail_uidvalidity", uv or "")
        return asked

    async def _read(self, m: dict) -> int:
        s = self.j.settings
        tz = ZoneInfo(s.timezone)
        now = datetime.now(tz)
        prompt = EXTRACT.format(now=now.strftime("%A %Y-%m-%d %H:%M"), tz=s.timezone, **m)
        extra = {**s.llm_extra_body, **self.j.brain.profile.get("think_off", {})}
        resp = await self.j.brain.client.chat.completions.create(
            model=s.llm_model, temperature=0, max_tokens=400,
            messages=[{"role": "user", "content": prompt}], **({"extra_body": extra} if extra else {}))
        text = (resp.choices[0].message.content or "").strip()
        found = re.search(r"\{.*\}", text, re.S)
        try:
            items = json.loads(found.group(0)).get("items", []) if found else []
        except ValueError:
            log.info("Email %r: no JSON from the model: %r", m["subject"][:60], text[:200])
            return 0
        asked = 0
        source = f"from {m['sender']}'s email" if m["sender"] else "from an email"
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict) or not it.get("what") or not it.get("when"):
                continue
            when = str(it["when"]).strip()
            try:
                at = datetime.fromisoformat(when if "T" in when else when + "T09:00")
            except ValueError:
                continue
            if (at.replace(tzinfo=tz) if at.tzinfo is None else at) < now:
                continue   # already past
            what = str(it["what"]).strip().rstrip(".")
            if it.get("type") == "event":
                args = {"title": what, "start": when, "notes": f"Added {source} ({m['subject'][:80]})."}
                if it.get("minutes"):
                    args["duration_minutes"] = int(it["minutes"])
                if it.get("location"):
                    args["location"] = str(it["location"])
                await self.j.brain.gate.request("add_event", args)
            else:
                await self.j.brain.gate.request("set_reminder", {"when": when if "T" in when else when + "T09:00",
                                                                 "text": f"{what} ({source})"})
            asked += 1
        log.info("Email %r from %s: %d thing(s) to ask about", m["subject"][:60], m["sender"], asked)
        return asked
