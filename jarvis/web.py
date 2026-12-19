"""The Jarvis web app: phone (installable on Android) and any browser.

Everything Jarvis keeps can also be seen and edited by hand here: calendar, reminders,
routines, trackers, lists, memory and approvals. Chat by typing or hold-to-talk, or turn on
hands-free mode so an open tab listens for "Hey Jarvis" and speaks his announcements.

Built on Starlette (the toolkit FastAPI sits on). Security: Jarvis can act for you, so the app
requires a password (WEB_PASSWORD); with none set, the app stays off. Sessions are random
tokens stored only as hashes. Behind a reverse proxy, put an extra login in front
(e.g. Cloudflare Access).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
import logging
import secrets
import time
import wave
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"


def app_version() -> str:
    """Jarvis's version, from pyproject.toml; open pages use it to notice an update."""
    import tomllib

    try:
        with open(Path(__file__).parent.parent / "pyproject.toml", "rb") as f:
            return tomllib.load(f)["project"]["version"]
    except (OSError, KeyError, ValueError):
        return "unknown"
SESSION_DAYS = 90
COOKIE = "jarvis_session"
PHONE_SESSION = "phone"


_ACTION_LABELS = {
    "log_event": "Logged", "undo_last_event": "Undid the last log", "set_next_due": "Changed when it's next due",
    "setup_tracker": "Set up a tracker",
    "delete_tracker": "Deleted a tracker", "merge_trackers": "Merged trackers", "tracker_status": "Checked a tracker",
    "add_to_list": "Added to a list", "check_off": "Ticked off", "remove_from_list": "Removed from a list",
    "show_lists": "Checked lists", "read_email": "Checked email", "delete_list": "Deleted a list",
    "set_reminder": "Set a reminder", "cancel_reminder": "Cancelled a reminder", "change_reminder": "Changed a reminder",
    "schedule_followup": "Scheduled a follow-up", "add_recurring_reminder": "Set a repeating reminder",
    "change_routine": "Changed a repeating reminder", "delete_routine": "Deleted a repeating reminder",
    "routine_exception": "Skipped a date", "list_reminders": "Checked reminders", "list_routines": "Checked routines",
    "set_home_location": "Saved your location", "set_pronunciation": "Learned a spelling",
    "add_event": "Added to the calendar", "change_event": "Changed an event", "cancel_event": "Cancelled an event",
    "find_events": "Checked the calendar", "get_event": "Checked an event", "get_agenda": "Checked the agenda",
    "remember": "Saved a note", "recall": "Searched notes", "forget": "Deleted notes",
    "get_weather": "Checked the weather", "get_time": "Checked the time", "think_deeply": "Thought it over",
    "add_promise": "Tracked a promise", "update_promise": "Updated a promise",
    "control_home": "Controlled the house", "name_device": "Named a device",
    "read_headlines": "Read the news", "read_article": "Read an article", "web_search": "Searched the web", "game_stats": "Got the box score", "scores": "Got the scores", "set_interest": "Updated your interests", "learn_lesson": "Learned a lesson", "forget_lesson": "Dropped a lesson",
    "morning_briefing": "Gathered the briefing", "home_status": "Checked the house", "server_status": "Checked the servers",
}


def _action(line: str) -> dict | None:
    """A tool line from the log as a short label plus the full detail."""
    if line.startswith("[memory] "):
        body = line[9:]
        if body.startswith("added note"):
            label = "Saved a note"
        elif body.startswith("updated note"):
            label = "Updated a note"
        elif body.startswith("deleted note"):
            label = "Deleted a note"
        elif body.startswith("updated key fact"):
            label = "Updated a key fact"
        elif body.startswith("named device"):
            label = "Named a device"
        elif body.startswith(("lesson", "updated lesson")):
            label = "Learned a lesson"
        elif body.startswith("dropped lesson"):
            label = "Dropped a lesson"
        elif body.startswith("interest"):
            label = "Learned an interest"
        elif body.startswith("dropped interest"):
            label = "Dropped an interest"
        elif body.startswith("promise") and body.endswith(("done", "dropped")):
            label = "Closed a promise"
        elif body.startswith("promise"):
            label = "Noted a promise"
        else:
            label = "Memory"
        return {"label": label, "detail": body.split(": ", 1)[-1]}
    if line.startswith("[approval"):
        if "approved" not in line[:40]:
            return {"label": "Denied", "detail": line}
        result = line.split("] ", 1)[-1]
        failed = _FAILED_RESULT.search(result[:300])
        if failed:
            return {"label": "Approved, but it failed", "detail": line}
        if "NOT confirmed" in result and "Done and confirmed" not in result:
            return {"label": "Approved, but not confirmed", "detail": line}
        return {"label": "Approved and done", "detail": line}
    if line.startswith("[action check] withheld"):
        return {"label": "Stopped a false 'done'", "detail": line.split(": ", 1)[-1]}
    if line.startswith(("[promise check]", "[action check]")):
        return None
    if line.startswith("quick_command() -> "):
        return {"label": "Done without the model", "detail": line[19:]}
    name, _, rest = line.partition("(")
    args, _, result = rest.partition(") -> ")
    label = _ACTION_LABELS.get(name, name.replace("_", " ").capitalize())
    try:
        parsed = json.loads(args or "{}")
    except ValueError:
        parsed = {}
    if result.startswith("Approval #"):  # the tool only asked; nothing happened yet
        what = " ".join(str(parsed.get(k, "")) for k in ("action", "target") if parsed.get(k)) or name
        return {"label": f"Asked your OK: {what}", "detail": f"{name}({args})\n→ {result}"}
    if name == "control_home" and parsed.get("action") and parsed.get("target"):
        verb = {"on": "Turned on", "off": "Turned off", "lock": "Locked", "unlock": "Unlocked", "open": "Opened",
                "close": "Closed", "activate": "Ran", "toggle": "Toggled"}.get(parsed["action"])
        if verb:
            label = f"{verb} {parsed['target']}"
    if _FAILED_RESULT.search(result[:300]):
        label = f"{label} (failed)"
    elif "NOT confirmed" in result and "Done and confirmed" not in result:
        label = f"{label} (not confirmed)"
    if name == "log_event" and parsed.get("name"):
        label = f"Logged {parsed['name']}"
    elif name in ("add_to_list", "check_off", "remove_from_list") and parsed.get("list"):
        label = f"{label.removesuffix(' a list')} {parsed['list']} list".replace("Ticked off ", "Ticked off on ")
    return {"label": label, "detail": f"{name}({args})\n→ {result}"}


_FAILED_RESULT = re.compile(r"^\s*(?:error|failed)|^\s*no [a-z ]{1,20} (?:#\d+|matches)\b|\b(?:can't|cannot|couldn't|could not|failed|no device|"
                            r"not found|isn't available|unavailable)\b", re.IGNORECASE)


def _source(session: str) -> str:
    """Where a conversation happened, in words."""
    if session == PHONE_SESSION:
        return "Typed"
    if session.startswith("room:"):
        name = session.split(":", 1)[1]
        return "Spoken" if name in ("web", "") else f"Spoken · {name}"
    if session.startswith("discord"):
        return "Discord"
    return session.capitalize()
UTC = timezone.utc


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message: str, status: int = 400):
    if not cond:
        raise ApiError(status, message)


# --- auth --------------------------------------------------------------------------------
class WebAuth:
    def __init__(self, memory, password: str):
        self.memory = memory
        self.password = password
        self._failures: list[float] = []

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def _sessions(self) -> dict[str, float]:
        try:
            return json.loads(self.memory.get("web_sessions") or "{}")
        except ValueError:
            return {}

    def _save(self, sessions: dict[str, float]) -> None:
        self.memory.put("web_sessions", json.dumps(sessions))

    def locked_out(self) -> bool:
        now = time.time()
        self._failures = [t for t in self._failures if now - t < 600]
        return len(self._failures) >= 10

    def login(self, password: str) -> str | None:
        if not self.password or self.locked_out():
            return None
        if not hmac.compare_digest(password.encode(), self.password.encode()):
            self._failures.append(time.time())
            return None
        token = secrets.token_urlsafe(32)
        sessions = {h: t for h, t in self._sessions().items() if time.time() - t < SESSION_DAYS * 86400}
        sessions[self._hash(token)] = time.time()
        self._save(sessions)
        return token

    def check(self, token: str | None) -> bool:
        if not token or not self.password:
            return False
        created = self._sessions().get(self._hash(token))
        return created is not None and time.time() - created < SESSION_DAYS * 86400

    def logout(self, token: str | None) -> None:
        if token:
            sessions = self._sessions()
            sessions.pop(self._hash(token), None)
            self._save(sessions)


def wav_bytes(audio, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    return buf.getvalue()


# --- everything the app shows and edits --------------------------------------------------
class WebService:
    def __init__(self, jarvis, stt=None, tts=None):
        self.j = jarvis
        self.m = jarvis.memory
        self.stt = stt
        self.tts = tts

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.j.settings.timezone)

    def today_date(self) -> date:
        return datetime.now(self.tz).date()

    # calendar ---------------------------------------------------------------------
    def agenda(self, start: str | None = None, days: int = 7) -> dict:
        from .routines import agenda, day_heading

        today = self.today_date()
        first = date.fromisoformat(start) if start else today
        out = []
        for i in range(max(1, min(days, 31))):
            d = date.fromordinal(first.toordinal() + i)
            out.append({"date": d.isoformat(), "heading": day_heading(d, today),
                        "items": agenda(self.m, self.tz, d, today)})
        return {"start": first.isoformat(), "days": out, "approvals": len(self.m.pending_approvals())}

    def next_up(self) -> dict:
        """The next timed thing today or in the next two days, for the phone widget."""
        from .routines import day_heading, timed_agenda

        now = datetime.now(self.tz)
        today = now.date()
        for i in range(3):
            d = date.fromordinal(today.toordinal() + i)
            for hhmm, item in timed_agenda(self.m, self.tz, d, today):
                if not hhmm or item.get("type") == "morning briefing" or (i == 0 and hhmm <= now.strftime("%H:%M")):
                    continue
                what = item.get("title") or item.get("text") or item.get("type", "")
                when = item.get("start") or item.get("time") or hhmm
                day = "" if i == 0 else day_heading(d, today).split(",")[0] + " "
                return {"what": what, "when": f"{day}{when}", "kind": item.get("type", "")}
        return {"what": "", "when": "", "kind": ""}

    def event(self, event_id: int) -> dict:
        from .events import _parse_local, describe_repeat, get_event

        row = get_event(self.m, event_id)
        need(row, "No such event.", 404)
        all_day = bool(row["all_day"])
        start, end = _parse_local(row["start"], all_day), _parse_local(row["end"], all_day)
        if all_day:
            end = end - timedelta(days=1)  # stored as the day after the last day
        repeat = row["rrule"] or ""
        for name, rule in (("daily", "FREQ=DAILY"), ("weekdays", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
                           ("weekly", "FREQ=WEEKLY"), ("biweekly", "FREQ=WEEKLY;INTERVAL=2"),
                           ("monthly", "FREQ=MONTHLY"), ("yearly", "FREQ=YEARLY")):
            if repeat.upper() == rule:
                repeat = name
        return {"id": row["id"], "title": row["title"], "all_day": all_day,
                "date": start.date().isoformat(), "end_date": end.date().isoformat(),
                "start": "" if all_day else start.strftime("%H:%M"), "end": "" if all_day else end.strftime("%H:%M"),
                "location": row["location"], "notes": row["notes"], "repeat": repeat,
                "repeat_text": describe_repeat(row["rrule"]) or "", "alert_minutes": row["alert_minutes"],
                "calendar": row["calendar"]}

    def save_event(self, data: dict, event_id: int | None = None) -> dict:
        from .events import _repeat_rule, get_event, save_event

        title = (data.get("title") or "").strip()
        need(title, "Give the event a title.")
        try:
            day = date.fromisoformat(data["date"])
            end_day = date.fromisoformat(data.get("end_date") or data["date"])
        except (KeyError, ValueError):
            raise ApiError(400, "Pick a date.") from None
        all_day = bool(data.get("all_day"))
        if all_day:
            need(end_day >= day, "The end date must be on or after the start date.")
            start = datetime.combine(day, datetime.min.time())
            end = datetime.combine(end_day, datetime.min.time()) + timedelta(days=1)
        else:
            try:
                start = datetime.combine(day, datetime.strptime(data.get("start") or "", "%H:%M").time())
                end = (datetime.combine(end_day, datetime.strptime(data["end"], "%H:%M").time())
                       if data.get("end") else start + timedelta(hours=1))
            except (KeyError, ValueError):
                raise ApiError(400, "Times look like 09:30.") from None
            need(end > start, "The end must be after the start.")
        try:
            rule = _repeat_rule(data.get("repeat") or None)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        alert = data.get("alert_minutes")
        alert = None if alert in (None, "", "default") else int(alert)
        old = get_event(self.m, event_id) if event_id else None
        if event_id:
            need(old, "No such event.", 404)
        new_id = save_event(
            self.m, title=title, start=start, end=end, all_day=all_day,
            tz=old["tz"] if old else self.j.settings.timezone, location=data.get("location") or "",
            notes=data.get("notes") or "", rrule=rule,
            exdates=json.loads(old["exdates"]) if (old and rule and rule == old["rrule"]) else [],
            alert_minutes=alert, calendar=old["calendar"] if old else "Jarvis",
            uid=old["uid"] if old else None, event_id=event_id)
        return self.event(new_id)

    def delete_event(self, event_id: int) -> None:
        from .events import delete_event, get_event

        need(get_event(self.m, event_id), "No such event.", 404)
        delete_event(self.m, event_id)

    def skip_event_day(self, event_id: int, day: str) -> None:
        from .events import _fmt_local, day_occurrences, get_event, skip_occurrence

        row = get_event(self.m, event_id)
        need(row, "No such event.", 404)
        need(row["rrule"], "Only repeating events can skip a day; delete this one instead.")
        occ = [o for o in day_occurrences(self.m, date.fromisoformat(day), self.tz) if o.event_id == event_id]
        need(occ, "It doesn't happen that day.")
        local = occ[0].start.astimezone(ZoneInfo(row["tz"])).replace(tzinfo=None)
        skip_occurrence(self.m, row, _fmt_local(local, bool(row["all_day"])))

    # briefing sources and interests ------------------------------------------------------
    def sources(self) -> dict:
        from .sources import SECTIONS, all_sources

        return {"sections": SECTIONS, "sources": all_sources(self.m)}

    def save_source(self, sid: int | None, data: dict) -> dict:
        from .sources import SECTIONS

        name, url = (data.get("name") or "").strip(), (data.get("url") or "").strip()
        section = data.get("section") or "other"
        need(name and url.startswith(("http://", "https://")), "Give it a name and a web address starting with http.")
        need(section in SECTIONS, "Pick a section.")
        keep = (data.get("keep") or "").strip()
        enabled = 0 if data.get("enabled") in (False, 0, "0", "false") else 1
        if sid:
            need(self.m._exec("UPDATE sources SET section=?, name=?, url=?, keep=?, enabled=? WHERE id=?",
                              (section, name, url, keep, enabled, sid)).rowcount, "That source no longer exists.", 404)
            return {"id": sid}
        from datetime import datetime as _dt, timezone as _tz

        return {"id": self.m._exec("INSERT INTO sources(section, name, url, keep, enabled, added) VALUES (?, ?, ?, ?, ?, ?)",
                                   (section, name, url, keep, enabled,
                                    _dt.now(_tz.utc).isoformat(timespec="seconds"))).lastrowid}

    def delete_source(self, sid: int) -> None:
        need(self.m._exec("DELETE FROM sources WHERE id=?", (sid,)).rowcount, "That source no longer exists.", 404)

    async def preview_source(self, sid: int) -> dict:
        rows = self.m._query("SELECT * FROM sources WHERE id=?", (sid,))
        need(rows, "That source no longer exists.", 404)
        try:
            items = await self.j.brain.briefing.reader.headlines(rows[0]["url"], rows[0]["keep"], limit=6)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "headlines": []}
        return {"ok": bool(items), "error": "" if items else "No headlines found on that page.",
                "headlines": [i["title"] for i in items]}

    def interests(self) -> dict:
        from .interests import KINDS, all_interests

        return {"kinds": KINDS, "interests": all_interests(self.m)}

    def add_interest(self, data: dict) -> dict:
        from .interests import add_interest

        topic = (data.get("topic") or "").strip()
        need(topic, "What's the interest?")
        new = add_interest(self.m, topic, data.get("kind") or "topic", data.get("symbol") or "", origin="you")
        need(new, "That's already one of your interests.")
        return {"id": new}

    # lessons ---------------------------------------------------------------------------
    def lessons(self) -> list[dict]:
        from .lessons import all_lessons

        return all_lessons(self.m)

    def save_lesson(self, data: dict, lid: int | None = None) -> dict:
        from . import lessons

        when, do = (data.get("situation") or "").strip(), (data.get("lesson") or "").strip()
        need(when and do, "A lesson needs when it applies and what to do.")
        phrase = (data.get("phrase") or "").strip()
        if lid is None:
            new_id, _ = lessons.add(self.m, when, do, source="added in the app", phrase=phrase)
            return {"id": new_id}
        need(lessons.update(self.m, lid, when, do), "That lesson no longer exists.", 404)
        self.m._exec("UPDATE lessons SET phrase=? WHERE id=?", (phrase or None, lid))
        return {"id": lid}

    def delete_lesson(self, lid: int) -> None:
        from .lessons import delete

        need(delete(self.m, lid), "That lesson no longer exists.", 404)
        # The conversation where it was taught would teach it again by example: clear it from view.
        self.j.brain.start_fresh()

    def start_fresh(self) -> None:
        self.j.brain.start_fresh()

    def delete_interest(self, iid: int) -> None:
        need(self.m._exec("DELETE FROM interests WHERE id=?", (iid,)).rowcount, "That interest no longer exists.", 404)

    # device names -------------------------------------------------------------------
    def _home(self):
        home = getattr(self.j.brain, "home", None)
        need(home is not None and home.enabled, "Home Assistant isn't set up (HA_URL and HA_TOKEN in .env).")
        return home

    async def device_names(self) -> dict:
        home = getattr(self.j.brain, "home", None)
        if home is None or not home.enabled:
            return {"enabled": False, "names": []}
        names = home.names()
        states = {}
        try:
            states = {s["entity_id"]: s.get("state") for s in await home.states()}
        except Exception:
            pass
        return {"enabled": True, "names": [{"entity": e, "name": n, "state": states.get(e, "not found")}
                                           for e, n in sorted(names.items(), key=lambda x: x[1].lower())]}

    async def set_device_name(self, data: dict) -> None:
        home = self._home()
        eid = (data.get("entity") or "").strip().lower().replace(" ", "_")
        name = (data.get("name") or "").strip()
        need(eid and name, "Give both the name and the entity id.")
        known = {s["entity_id"] for s in await home.states(fresh=True)}
        if eid not in known:
            from .homeassistant import closest_entities

            close = closest_entities(eid, known)
            need(False, f"There's no {eid} in Home Assistant." +
                 (f" Closest: {', '.join(e for e, _ in close[:3])}" if close else ""))
        if data.get("old") and data["old"] != eid:
            home.set_name(data["old"], None)
        home.set_name(eid, name)

    def delete_device_name(self, entity: str) -> None:
        self._home().set_name(entity, None)

    # promises ---------------------------------------------------------------------
    def promises(self) -> dict:
        from . import promises as pr

        out = []
        for p in pr.open_promises(self.m):
            item = {"id": p["id"], "text": p["text"], "when_text": pr.when_text(p, self.tz),
                    "check_in": "", "day": "", "time": ""}
            if p["due_utc"]:
                item.update(check_in="time", time=self._local_iso(p["due_utc"]))
            elif p["due_day"]:
                item.update(check_in="day", day=p["due_day"])
            out.append(item)
        return {"promises": out}

    def _promise_when(self, data: dict) -> str:
        kind = data.get("check_in") or ""
        if kind == "day":
            need(data.get("day"), "Pick a day.")
            return data["day"]
        if kind == "time":
            need(data.get("time"), "Pick a date and time.")
            return data["time"]
        return ""

    def add_promise(self, data: dict) -> dict:
        from . import promises as pr

        text = (data.get("text") or "").strip()
        need(text, "What do you need to do?")
        return {"id": pr.add(self.m, text, self._promise_when(data), self.tz)}

    def update_promise(self, pid: int, data: dict) -> None:
        from . import promises as pr

        text = (data.get("text") or "").strip()
        need(text, "What do you need to do?")
        need(pr.update(self.m, pid, text=text, when=self._promise_when(data), tz=self.tz, set_when=True),
             "That promise no longer exists.", 404)

    def close_promise(self, pid: int, status: str) -> None:
        from . import promises as pr

        need(pr.close(self.m, pid, status), "That promise is already closed.", 404)

    def delete_promise(self, pid: int) -> None:
        from . import promises as pr

        need(pr.delete(self.m, pid), "That promise no longer exists.", 404)

    # reminders and routines ---------------------------------------------------------
    def _local_iso(self, utc_iso: str) -> str:
        return datetime.fromisoformat(utc_iso).astimezone(self.tz).strftime("%Y-%m-%dT%H:%M")

    def _utc_from_local(self, local: str) -> str:
        try:
            dt = datetime.fromisoformat(local.strip().replace(" ", "T"))
        except ValueError:
            raise ApiError(400, "Pick a date and time.") from None
        return (dt if dt.tzinfo else dt.replace(tzinfo=self.tz)).astimezone(UTC).isoformat(timespec="seconds")

    def reminders(self) -> dict:
        from .routines import days_text, describe

        ones = [{"id": r["id"], "text": r["text"], "when": self._local_iso(r["due_utc"]), "kind": r["kind"]}
                for r in self.m.pending_reminders(kind=None)]
        routines = []
        for r in self.m.routines():
            routines.append({"id": r["id"], "kind": r["kind"], "text": r["text"], "time": r["time"],
                             "days": r["days"], "days_text": days_text(r["days"]), "enabled": bool(r["enabled"]),
                             "skip_holidays": bool(r["skip_holidays"]), "skip_dates": json.loads(r["skip_dates"]),
                             "extra_dates": json.loads(r["extra_dates"]), "description": describe(r)})
        return {"reminders": ones, "routines": routines}

    def add_reminder(self, data: dict) -> None:
        text = (data.get("text") or "").strip()
        need(text, "What should the reminder say?")
        due = self._utc_from_local(data.get("when") or "")
        need(datetime.fromisoformat(due) > datetime.now(UTC), "That time has already passed.")
        from .intents import to_you

        self.m.add_reminder(due, to_you(text))

    def update_reminder(self, reminder_id: int, data: dict) -> None:
        row = self.m.get_reminder(reminder_id)
        need(row is not None and row["status"] == "pending", "No such reminder.", 404)
        self.m.update_reminder(reminder_id, text=data.get("text") or None,
                               due_utc=self._utc_from_local(data["when"]) if data.get("when") else None)

    def delete_reminder(self, reminder_id: int) -> None:
        need(self.m.set_reminder_status(reminder_id, "cancelled"), "No such reminder.", 404)

    def _routine_fields(self, data: dict) -> dict:
        from .routines import normalise_days, parse_hhmm

        fields = {}
        if "time" in data:
            try:
                parse_hhmm(data["time"])
            except (ValueError, TypeError):
                raise ApiError(400, "Times look like 07:30.") from None
            fields["time"] = data["time"]
        if "days" in data:
            try:
                fields["days"] = normalise_days(data["days"])
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
            need(fields["days"], "Pick at least one day.")
        for key in ("enabled", "skip_holidays"):
            if key in data:
                fields[key] = int(bool(data[key]))
        if "text" in data:
            fields["text"] = (data["text"] or "").strip()
        for key in ("skip_dates", "extra_dates"):
            if key in data:
                fields[key] = json.dumps(sorted({date.fromisoformat(d).isoformat() for d in data[key]}))
        return fields

    def add_routine(self, data: dict) -> None:
        f = self._routine_fields({"time": data.get("time", ""), "days": data.get("days", ""),
                                  "text": data.get("text", "")})
        need(f.get("text"), "What should he remind you about?")
        rid = self.m.add_routine("reminder", f["text"], f["time"], f["days"])
        if data.get("skip_holidays"):
            self.m.update_routine(rid, skip_holidays=1)

    def update_routine(self, routine_id: int, data: dict) -> None:
        row = self.m.get_routine(routine_id)
        need(row, "No such routine.", 404)
        fields = self._routine_fields(data)
        if row["kind"] == "briefing":
            fields.pop("text", None)
        if fields:
            self.m.update_routine(routine_id, **fields)

    def delete_routine(self, routine_id: int) -> None:
        row = self.m.get_routine(routine_id)
        need(row, "No such routine.", 404)
        need(row["kind"] != "briefing", "The morning briefing can be paused but not deleted.")
        self.m.delete_routine(routine_id)

    # trackers -----------------------------------------------------------------------
    def trackers(self) -> list[dict]:
        from .trackers import _fmt_hours, all_trackers, status_text

        return [{"id": t["id"], "name": t["name"], "status": status_text(self.m, t, self.tz),
                 "every": _fmt_hours(t["every_hours"]), "max": t["max_count"],
                 "per": _fmt_hours(t["per_hours"]) if t["per_hours"] else "",
                 "not_before": bool(t["not_before"]), "remind": bool(t["remind"])}
                for t in all_trackers(self.m)]

    async def run_tool(self, name: str, args: dict) -> str:
        tool = self.j.registry.get(name)
        need(tool, f"Unknown action {name}.", 500)
        return await tool.run(self.j.context(session=PHONE_SESSION, channel="phone"), args)

    def _tracker_name(self, tracker_id: int) -> str:
        row = self.m._query("SELECT name FROM trackers WHERE id=?", (tracker_id,))
        need(row, "No such tracker.", 404)
        return row[0]["name"]

    async def save_tracker(self, data: dict, tracker_id: int | None = None) -> str:
        from .trackers import parse_duration

        name = (data.get("name") or "").strip()
        need(name, "Give it a name.")
        try:
            parse_duration(data.get("every") or "")
            if data.get("max"):
                parse_duration(data.get("per") or "24 hours")
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        if tracker_id is not None:
            if self._tracker_name(tracker_id) != name:
                self.m._exec("UPDATE trackers SET name=? WHERE id=?", (name, tracker_id))
        args = {"name": name, "every": data["every"], "not_before": bool(data.get("not_before")),
                "remind": data.get("remind", True) is not False}
        if data.get("max"):
            args.update({"max": int(data["max"]), "per": data.get("per") or "24 hours"})
        elif tracker_id is not None:
            self.m._exec("UPDATE trackers SET max_count=NULL, per_hours=NULL WHERE id=?", (tracker_id,))
        return await self.run_tool("setup_tracker", args)

    async def log_tracker(self, tracker_id: int, when: str | None = None) -> str:
        args = {"tracker": self._tracker_name(tracker_id)}
        if when:
            args["when"] = when
        result = await self.run_tool("log_event", args)
        return result.split(" WARNING:")[0] + (" (That was early.)" if "WARNING" in result else "")

    async def undo_tracker(self, tracker_id: int) -> str:
        return await self.run_tool("undo_last_event", {"tracker": self._tracker_name(tracker_id)})

    async def delete_tracker(self, tracker_id: int) -> str:
        return await self.run_tool("delete_tracker", {"tracker": self._tracker_name(tracker_id)})

    # lists --------------------------------------------------------------------------
    def lists(self) -> list[dict]:
        from .lists import all_lists

        return all_lists(self.m)

    def add_list(self, name: str) -> None:
        from .lists import create_list

        need((name or "").strip(), "Give the list a name.")
        create_list(self.m, name)

    def rename_list(self, list_id: int, name: str) -> None:
        need((name or "").strip(), "Give the list a name.")
        need(self.m._exec("UPDATE lists SET name=? WHERE id=?", (name.strip(), list_id)).rowcount,
             "No such list.", 404)

    def delete_list(self, list_id: int) -> None:
        self.m._exec("DELETE FROM list_items WHERE list_id=?", (list_id,))
        need(self.m._exec("DELETE FROM lists WHERE id=?", (list_id,)).rowcount, "No such list.", 404)

    def add_item(self, list_id: int, text: str) -> None:
        from .lists import add_items

        need(self.m._query("SELECT 1 FROM lists WHERE id=?", (list_id,)), "No such list.", 404)
        need((text or "").strip(), "Type something to add.")
        add_items(self.m, list_id, [text])

    def update_item(self, item_id: int, data: dict) -> None:
        row = self.m._query("SELECT * FROM list_items WHERE id=?", (item_id,))
        need(row, "No such item.", 404)
        text = (data.get("text") or row[0]["text"]).strip()
        done = int(bool(data["done"])) if "done" in data else row[0]["done"]
        self.m._exec("UPDATE list_items SET text=?, done=? WHERE id=?", (text, done, item_id))

    def delete_item(self, item_id: int) -> None:
        need(self.m._exec("DELETE FROM list_items WHERE id=?", (item_id,)).rowcount, "No such item.", 404)

    def clear_done(self, list_id: int) -> None:
        self.m._exec("DELETE FROM list_items WHERE list_id=? AND done=1", (list_id,))

    # memory ---------------------------------------------------------------------------
    def memory(self, q: str = "") -> dict:
        facts = [{"id": f["id"], "text": f["text"]} for f in self.m.list_facts()]
        notes = self.m.search_notes(q, limit=50) if q.strip() else self.m.list_notes(100)
        return {"facts": facts,
                "notes": [{"id": n["id"], "text": n["text"], "created": n["created"][:10]} for n in notes]}

    def add_memory(self, kind: str, text: str) -> None:
        need(kind in ("facts", "notes"), "Unknown kind.", 404)
        need((text or "").strip(), "Type something to remember.")
        (self.m.add_fact if kind == "facts" else self.m.add_note)(text)

    def update_memory(self, kind: str, item_id: int, text: str) -> None:
        need(kind in ("facts", "notes"), "Unknown kind.", 404)
        need((text or "").strip(), "It can't be empty; delete it instead.")
        fn = self.m.update_fact if kind == "facts" else self.m.update_note
        need(fn(item_id, text), "Not found.", 404)

    def delete_memory(self, kind: str, item_id: int) -> None:
        need(kind in ("facts", "notes"), "Unknown kind.", 404)
        fn = self.m.remove_fact if kind == "facts" else self.m.delete_note
        need(fn(item_id), "Not found.", 404)

    # approvals and chat -----------------------------------------------------------------
    def approvals(self) -> list[dict]:
        out = []
        for r in self.m.pending_approvals():
            d = dict(r)
            try:
                d["args"] = json.loads(d.get("args") or "{}")
            except (TypeError, ValueError):
                pass
            out.append(d)
        return out

    async def approve(self, approval_id: int) -> str:
        return await self.j.gate.approve(approval_id, self.j.context(session=PHONE_SESSION, channel="phone"))

    def deny(self, approval_id: int) -> str:
        return self.j.gate.deny(approval_id)

    async def chat(self, text: str) -> str:
        need((text or "").strip(), "Type a message.")
        return await self.j.brain.respond(text, session=PHONE_SESSION, channel="phone")

    # --- the conversation log ---------------------------------------------------------
    _SKIP = ("selftest", "bench")

    def _source_sql(self, source: str | None) -> tuple[str, list]:
        marks = ",".join("?" * len(self._SKIP))
        sql, params = f"session NOT IN ({marks})", list(self._SKIP)
        if source == "typed":
            sql += " AND session=?"
            params.append(PHONE_SESSION)
        elif source == "spoken":
            sql += " AND session LIKE 'room:%'"
        return sql, params

    def _rows(self, where: str, params: list, order: str, limit: int, source: str | None) -> list:
        src, sp = self._source_sql(source)
        return self.m._query(
            f"SELECT id, session, role, content, created FROM messages WHERE role IN ('user','assistant') "
            f"AND {src} AND {where} ORDER BY id {order} LIMIT ?", (*sp, *params, limit))

    def _item(self, r) -> dict:
        text, role = r["content"], r["role"]
        auto = role == "user" and text.startswith("[")  # the scheduler's prompts, not the user's words
        if auto:
            text = text[1:text.find("]")] if "]" in text else text
            text = text.split(",")[0]
        item = {"id": r["id"], "role": "auto" if auto else role, "text": text, "at": r["created"],
                "source": _source(r["session"])}
        if role == "assistant":
            item["actions"] = self._actions(r)
        elif role == "user":
            notes = self._heard_notes(r)
            if notes:
                item["actions"] = notes
        return item

    def _heard_notes(self, r) -> list[dict]:
        """For something heard that got no answer: what became of it."""
        rows = self.m._query("SELECT role, content FROM messages WHERE session=? AND id > ? ORDER BY id LIMIT 3",
                             (r["session"], r["id"]))
        out = []
        for x in rows:
            if x["role"] != "tool" or not x["content"].startswith("[heard] "):
                break
            body = x["content"][8:]
            label, _, detail = body.partition(" | ")
            out.append({"label": label, "detail": detail or label})
        return out

    def _actions(self, r) -> list[dict]:
        """What Jarvis did for this reply: the tools it used, quick commands, and notes or promises saved."""
        sid, rid = r["session"], r["id"]
        prev = self.m._query("SELECT MAX(id) AS m FROM messages WHERE session=? AND role IN ('user','assistant') "
                             "AND id < ?", (sid, rid))[0]["m"] or 0
        nxt = self.m._query("SELECT MIN(id) AS m FROM messages WHERE session=? AND role IN ('user','assistant') "
                            "AND id > ?", (sid, rid))[0]["m"] or 2**62
        # One indexed range (this session, between the neighbouring messages), sorted out here:
        # tool rows before the reply are its actions; memory-pass rows after it belong to it too.
        rows = self.m._query("SELECT id, content FROM messages WHERE session=? AND id > ? AND id < ? "
                             "AND role='tool' ORDER BY id", (sid, prev, nxt))
        mine = [x["content"] for x in rows
                if (x["id"] < rid) != x["content"].startswith("[memory]") and not x["content"].startswith("[heard] ")]
        return [a for a in (_action(c) for c in mine) if a]

    def history(self, before: int | None = None, after: int | None = None, around: int | None = None,
                day: str | None = None, source: str | None = None, limit: int = 50) -> dict:
        """A stretch of the conversation log across every device, oldest first.

        Default: the latest messages. before/after page backwards and forwards; around or day
        jump to a message or a date and return messages on both sides of it.
        """
        limit = max(1, min(limit, 200))
        target = None
        if day:
            start = datetime.combine(date.fromisoformat(day), datetime.min.time(), self.tz).astimezone(timezone.utc)
            first = self._rows("created >= ?", [start.isoformat(timespec="seconds")], "ASC", 1, source)
            if not first:
                return {"messages": [], "older": self._has("id > 0", [], source), "newer": False, "target": None}
            around = target = first[0]["id"]
        if around:
            target = target or around
            older = self._rows("id < ?", [around], "DESC", limit // 2, source)
            newer = self._rows("id >= ?", [around], "ASC", limit // 2, source)
            rows = list(reversed(older)) + list(newer)
        elif after:
            rows = self._rows("id > ?", [after], "ASC", limit, source)
        else:
            rows = list(reversed(self._rows("id < ?", [before or 2**62], "DESC", limit, source)))
        if not rows:
            return {"messages": [], "older": False, "newer": False, "target": target}
        return {
            "messages": [self._item(r) for r in rows],
            "older": self._has("id < ?", [rows[0]["id"]], source),
            "newer": self._has("id > ?", [rows[-1]["id"]], source),
            "target": target,
        }

    def _has(self, where: str, params: list, source: str | None) -> bool:
        return bool(self._rows(where, params, "ASC", 1, source))

    def search_history(self, q: str, source: str | None = None, limit: int = 60) -> dict:
        q = q.strip()
        need(len(q) >= 2, "Type at least two letters to search.")
        rows = self._rows("instr(lower(content), lower(?)) > 0", [q], "DESC", limit, source)
        return {"results": [self._item(r) for r in rows]}

    def engines(self):
        if self.stt is None or self.tts is None:
            from .voice.engines import Transcriber, make_speaker

            s = self.j.settings
            if self.stt is None:
                self.stt = Transcriber(s.stt_model, s.stt_device, s.stt_compute)
                self.stt.vocabulary = self.j.memory.vocabulary  # spell known names right
            self.tts = self.tts or make_speaker(s)
        return self.stt, self.tts

    async def voice(self, data: bytes) -> dict:
        """A hold-to-talk clip: transcribe, answer, and speak the answer back."""
        import numpy as np
        from faster_whisper.audio import decode_audio

        from .voice.engines import speakable

        stt, tts = await asyncio.to_thread(self.engines)
        samples = await asyncio.to_thread(decode_audio, io.BytesIO(data), 16000)
        audio = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
        heard = (await asyncio.to_thread(stt.transcribe, audio)).strip()
        if not heard:
            return {"heard": "", "reply": "", "audio": None}
        reply = await self.j.brain.respond(heard, session=PHONE_SESSION, channel="voice")
        speech, rate = await asyncio.to_thread(tts.synthesize, speakable(reply))
        return {"heard": heard, "reply": reply,
                "audio": base64.b64encode(wav_bytes(speech, rate)).decode() if speech.size else None}


# --- the web app ---------------------------------------------------------------------------
def wake_model_folder():
    """Where openWakeWord keeps its models (None if it isn't installed)."""
    try:
        import openwakeword
    except ImportError:
        return None
    return Path(openwakeword.__file__).parent / "resources" / "models"


def create_web_app(jarvis, stt=None, tts=None, hub=None, satellites=None):
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
    from starlette.routing import Route

    s = jarvis.settings
    auth = WebAuth(jarvis.memory, s.web_password)
    svc = WebService(jarvis, stt, tts)

    def endpoint(fn, public: bool = False):
        async def handler(request: Request):
            resp = await _handle(request)
            resp.headers["X-Jarvis-Version"] = version  # an open page reloads when this changes
            return resp

        async def _handle(request: Request):
            if not public and not auth.check(request.cookies.get(COOKIE)):
                return JSONResponse({"error": "Please sign in."}, status_code=401)
            try:
                result = await fn(request, request.path_params)
            except ApiError as exc:
                return JSONResponse({"error": exc.message}, status_code=exc.status)
            except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
                return JSONResponse({"error": f"That request didn't make sense ({exc})."}, status_code=400)
            except Exception as exc:
                log.exception("web request failed: %s", request.url.path)
                return JSONResponse({"error": f"Something went wrong: {exc}"}, status_code=500)
            if isinstance(result, Response):
                return result
            return JSONResponse(result if result is not None else {"ok": True})
        return handler

    async def body(request) -> dict:
        raw = await request.body()
        return json.loads(raw) if raw else {}

    # auth
    async def login(req, p):
        token = auth.login((await body(req)).get("password", ""))
        if not token:
            await asyncio.sleep(1)  # slow down guessing
            raise ApiError(401, "Too many attempts. Try again in a few minutes." if auth.locked_out()
                           else "Wrong password.")
        resp = JSONResponse({"ok": True, "name": s.user_name})
        resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=s.web_public_url.startswith("https"), samesite="strict")
        return resp

    async def logout(req, p):
        auth.logout(req.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    async def me(req, p):
        return {"ok": True, "name": s.user_name, "hands_free": hub is not None}

    # quiet hours, from the app's Settings (or by telling Jarvis)
    async def quiet_hours(req, p):
        if req.method == "POST":
            from .tools.builtin import save_quiet_hours

            b = await body(req)
            said = save_quiet_hours(svc.m, s, str(b.get("start", "")), str(b.get("end", "")))
            need(said.startswith("Quiet hours are now"), said)
            return {"start": s.quiet_start, "end": s.quiet_end, "said": said}
        return {"start": s.quiet_start, "end": s.quiet_end}

    # the Android app: where its pushes come from, and the widget's next item
    async def phone(req, p):
        return {"name": s.user_name, "version": version, "ntfy_url": s.ntfy_url,
                "ntfy_topic": s.ntfy_topic, "ntfy_token": s.ntfy_token}

    async def phone_next(req, p):
        return svc.next_up()

    # the phone's own "Hey Jarvis" listener uses the very model files the rooms use
    def wake_files() -> dict:
        folder = wake_model_folder()
        need(folder is not None and folder.is_dir(), "The wake-word models aren't installed on the server.", 404)
        model = sorted(folder.glob(f"{s.wake_model}*.onnx"))
        need(bool(model), f"No {s.wake_model} model on the server.", 404)
        return {"mel": folder / "melspectrogram.onnx", "embedding": folder / "embedding_model.onnx", "wake": model[-1]}

    async def phone_wakeword(req, p):
        files = wake_files()
        return {"threshold": s.wake_threshold, "files": {k: v.name for k, v in files.items()}}

    async def phone_wakeword_file(req, p):
        path = next((f for f in wake_files().values() if f.name == p["name"]), None)
        need(path is not None and path.is_file(), "No such model file.", 404)
        return Response(path.read_bytes(), media_type="application/octet-stream")

    # calendar
    async def agenda(req, p):
        return svc.agenda(req.query_params.get("start"), int(req.query_params.get("days", 7)))

    async def event_get(req, p):
        return svc.event(p["id"])

    async def event_create(req, p):
        return svc.save_event(await body(req))

    async def event_update(req, p):
        return svc.save_event(await body(req), p["id"])

    async def event_delete(req, p):
        svc.delete_event(p["id"])

    async def event_skip(req, p):
        svc.skip_event_day(p["id"], (await body(req))["date"])

    # reminders, routines
    async def reminders(req, p):
        return svc.reminders()

    async def sources_list(req, p):
        return svc.sources()

    async def source_create(req, p):
        return svc.save_source(None, await body(req))

    async def source_update(req, p):
        return svc.save_source(p["id"], await body(req))

    async def source_delete(req, p):
        svc.delete_source(p["id"])

    async def source_preview(req, p):
        return await svc.preview_source(p["id"])

    async def fresh(req, p):
        svc.start_fresh()

    async def lessons_list(req, p):
        return {"lessons": svc.lessons()}

    async def lesson_create(req, p):
        return svc.save_lesson(await body(req))

    async def lesson_update(req, p):
        return svc.save_lesson(await body(req), p["id"])

    async def lesson_delete(req, p):
        svc.delete_lesson(p["id"])

    async def interests_list(req, p):
        return svc.interests()

    async def interest_create(req, p):
        return svc.add_interest(await body(req))

    async def interest_delete(req, p):
        svc.delete_interest(p["id"])

    async def device_names(req, p):
        return await svc.device_names()

    async def device_name_set(req, p):
        await svc.set_device_name(await body(req))

    async def device_name_delete(req, p):
        svc.delete_device_name(p["entity"])

    async def promises_list(req, p):
        return svc.promises()

    async def promise_create(req, p):
        return svc.add_promise(await body(req))

    async def promise_update(req, p):
        svc.update_promise(p["id"], await body(req))

    async def promise_done(req, p):
        svc.close_promise(p["id"], "done")

    async def promise_drop(req, p):
        svc.close_promise(p["id"], "dropped")

    async def promise_delete(req, p):
        svc.delete_promise(p["id"])

    async def reminder_create(req, p):
        svc.add_reminder(await body(req))

    async def reminder_update(req, p):
        svc.update_reminder(p["id"], await body(req))

    async def reminder_delete(req, p):
        svc.delete_reminder(p["id"])

    async def routine_create(req, p):
        svc.add_routine(await body(req))

    async def routine_update(req, p):
        svc.update_routine(p["id"], await body(req))

    async def routine_delete(req, p):
        svc.delete_routine(p["id"])

    # trackers
    async def trackers(req, p):
        return svc.trackers()

    async def tracker_create(req, p):
        return {"result": await svc.save_tracker(await body(req)), "trackers": svc.trackers()}

    async def tracker_update(req, p):
        return {"result": await svc.save_tracker(await body(req), p["id"]), "trackers": svc.trackers()}

    async def tracker_delete(req, p):
        return {"result": await svc.delete_tracker(p["id"]), "trackers": svc.trackers()}

    async def tracker_log(req, p):
        return {"result": await svc.log_tracker(p["id"], (await body(req)).get("when")), "trackers": svc.trackers()}

    async def tracker_undo(req, p):
        return {"result": await svc.undo_tracker(p["id"]), "trackers": svc.trackers()}

    # lists
    async def lists(req, p):
        return svc.lists()

    async def list_create(req, p):
        svc.add_list((await body(req)).get("name", ""))
        return svc.lists()

    async def list_update(req, p):
        svc.rename_list(p["id"], (await body(req)).get("name", ""))
        return svc.lists()

    async def list_delete(req, p):
        svc.delete_list(p["id"])
        return svc.lists()

    async def item_create(req, p):
        svc.add_item(p["id"], (await body(req)).get("text", ""))
        return svc.lists()

    async def list_clear(req, p):
        svc.clear_done(p["id"])
        return svc.lists()

    async def item_update(req, p):
        svc.update_item(p["id"], await body(req))
        return svc.lists()

    async def item_delete(req, p):
        svc.delete_item(p["id"])
        return svc.lists()

    # memory
    async def memory(req, p):
        return svc.memory(req.query_params.get("q", ""))

    async def memory_create(req, p):
        svc.add_memory(p["kind"], (await body(req)).get("text", ""))

    async def memory_update(req, p):
        svc.update_memory(p["kind"], p["id"], (await body(req)).get("text", ""))

    async def memory_delete(req, p):
        svc.delete_memory(p["kind"], p["id"])

    # approvals, chat
    async def approvals(req, p):
        return svc.approvals()

    async def approve(req, p):
        return {"result": await svc.approve(p["id"])}

    async def deny(req, p):
        return {"result": svc.deny(p["id"])}

    async def history(req, p):
        q = req.query_params

        def num(k):
            v = q.get(k)
            return int(v) if v and v.isdigit() else None

        if q.get("q"):
            return svc.search_history(q["q"], q.get("source"))
        return svc.history(before=num("before"), after=num("after"), around=num("around"),
                           day=q.get("day") or None, source=q.get("source") or None)

    async def chat(req, p):
        return {"reply": await svc.chat((await body(req)).get("text", ""))}

    async def voice(req, p):
        form = await req.form()
        upload = form.get("audio")
        need(upload is not None, "No recording received.")
        data = await upload.read()
        need(len(data) <= 10_000_000, "That recording is too long.", 413)
        return await svc.voice(data)

    # voice clips of pushed messages, and the notification sound (see clips.py)
    from .clips import Clips

    clips = Clips(s.data_dir / "clips")

    async def clip_text(req, p):
        text = clips.text(p["cid"])
        need(text is not None, "That message has expired.", 404)
        return {"text": text}

    async def clip_audio(req, p):
        wav = clips.audio(p["cid"])
        need(wav is not None, "That message has expired.", 404)
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})

    async def ringtone(req, p):
        need(hub is not None, "The voice isn't available on this server.", 404)
        text = (req.query_params.get("text") or "Pardon me, sir.").strip()[:120]
        wav = await hub.voice_clip(text)
        need(wav is not None, "Couldn't make the sound; check the log.", 500)
        return Response(wav, media_type="audio/wav",
                        headers={"Content-Disposition": 'attachment; filename="jarvis-notification.wav"'})

    # room units fetch his voice here, by an unguessable id (they can't sign in); see satellites.py
    async def satellite_audio(request):
        from starlette.responses import StreamingResponse

        stream = satellites.streams.get(request.path_params["sid"]) if satellites else None
        who = request.client.host if request.client else "?"
        if stream is None:
            log.warning("Room unit audio: %s asked for an answer that isn't here (%s...)", who,
                        request.path_params["sid"][:6])
            return Response(status_code=404)
        log.info("Room unit audio: %s is fetching his answer (%s...)", who, request.path_params["sid"][:6])
        fmt = request.path_params.get("fmt", "wav")
        if fmt not in ("wav", "flac"):
            return Response(status_code=404)
        return StreamingResponse(satellites.streams.body(stream, fmt),
                                 media_type="audio/flac" if fmt == "flac" else "audio/wav",
                                 headers={"Cache-Control": "no-store"})

    # hands-free rooms (see rooms.py)
    async def room_events(req, p):
        need(hub is not None, "Hands-free mode isn't available on this server.", 404)
        room = await hub.connect(p["rid"])

        async def stream():
            try:
                async for chunk in room.events():
                    yield chunk
            finally:
                await hub.disconnect(p["rid"], room)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def room_audio(req, p):
        need(hub is not None, "Hands-free mode isn't available.", 404)
        captured, client_now = req.headers.get("x-captured-at"), req.headers.get("x-client-now")
        delay = None
        if captured and client_now and captured.isdigit() and client_now.isdigit():
            # how long the audio took to get here; the tab's own clock cancels out of the first part
            import time as _t

            delay = (int(client_now) - int(captured)) / 1000 + max(0.0, _t.time() - int(client_now) / 1000)
        def ms(name):
            v = req.headers.get(name, "")
            return int(v) / 1000 if v.isdigit() else 0.0

        need(hub.audio(p["rid"], await req.body(), delay, ms("x-mic-gap"), ms("x-upload-ms")),
             "That hands-free session has ended.", 410)

    async def room_played(req, p):
        need(hub is not None, "Hands-free mode isn't available.", 404)
        hub.played(p["rid"], (await body(req)).get("id"))

    async def room_listen(req, p):
        need(hub is not None, "Hands-free mode isn't available.", 404)
        return {"listening": hub.listen(p["rid"], locked=bool((await body(req)).get("locked")))}

    async def room_interrupt(req, p):
        need(hub is not None, "Hands-free mode isn't available.", 404)
        return {"interrupted": await hub.interrupt(p["rid"])}

    async def health(req, p):
        return {"jarvis": "ok"}

    def static(name: str, media: str | None = None):
        async def handler(request):
            resp = FileResponse(STATIC / name, media_type=media)
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        return handler

    version = app_version()

    async def index_page(request):
        # The page carries the version it was built from, so it can tell when the server moves on.
        # Each version gets its own file addresses (app.js?v=0.8.2), so no cache along the way
        # (the browser, Cloudflare, the proxy) can hand out an old copy after an update.
        html = (STATIC / "index.html").read_text().replace(
            "</head>", f'  <meta name="jarvis-version" content="{version}">\n</head>', 1)
        for name in ("/app.js", "/style.css", "/manifest.webmanifest"):
            html = html.replace(f'"{name}"', f'"{name}?v={version}"')
        return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})

    E = endpoint
    routes = [
        Route("/api/login", E(login, public=True), methods=["POST"]),
        Route("/satellite/audio/{sid:str}.{fmt:str}", satellite_audio),
        Route("/api/logout", E(logout, public=True), methods=["POST"]),
        Route("/api/me", E(me)),
        Route("/api/agenda", E(agenda)),
        Route("/api/phone", E(phone)),
        Route("/api/quiet-hours", E(quiet_hours), methods=["GET", "POST"]),
        Route("/api/phone/next", E(phone_next)),
        Route("/api/phone/wakeword", E(phone_wakeword)),
        Route("/api/phone/wakeword/{name:str}", E(phone_wakeword_file)),
        Route("/api/events", E(event_create), methods=["POST"]),
        Route("/api/events/{id:int}", E(event_get), methods=["GET"]),
        Route("/api/events/{id:int}", E(event_update), methods=["PUT"]),
        Route("/api/events/{id:int}", E(event_delete), methods=["DELETE"]),
        Route("/api/events/{id:int}/skip", E(event_skip), methods=["POST"]),
        Route("/api/sources", E(sources_list), methods=["GET"]),
        Route("/api/sources", E(source_create), methods=["POST"]),
        Route("/api/sources/{id:int}", E(source_update), methods=["PUT"]),
        Route("/api/sources/{id:int}", E(source_delete), methods=["DELETE"]),
        Route("/api/sources/{id:int}/preview", E(source_preview), methods=["GET"]),
        Route("/api/fresh-start", E(fresh), methods=["POST"]),
        Route("/api/lessons", E(lessons_list), methods=["GET"]),
        Route("/api/lessons", E(lesson_create), methods=["POST"]),
        Route("/api/lessons/{id:int}", E(lesson_update), methods=["PUT"]),
        Route("/api/lessons/{id:int}", E(lesson_delete), methods=["DELETE"]),
        Route("/api/interests", E(interests_list), methods=["GET"]),
        Route("/api/interests", E(interest_create), methods=["POST"]),
        Route("/api/interests/{id:int}", E(interest_delete), methods=["DELETE"]),
        Route("/api/device-names", E(device_names), methods=["GET"]),
        Route("/api/device-names", E(device_name_set), methods=["PUT"]),
        Route("/api/device-names/{entity}", E(device_name_delete), methods=["DELETE"]),
        Route("/api/promises", E(promises_list), methods=["GET"]),
        Route("/api/promises", E(promise_create), methods=["POST"]),
        Route("/api/promises/{id:int}", E(promise_update), methods=["PUT"]),
        Route("/api/promises/{id:int}", E(promise_delete), methods=["DELETE"]),
        Route("/api/promises/{id:int}/done", E(promise_done), methods=["POST"]),
        Route("/api/promises/{id:int}/drop", E(promise_drop), methods=["POST"]),
        Route("/api/reminders", E(reminders), methods=["GET"]),
        Route("/api/reminders", E(reminder_create), methods=["POST"]),
        Route("/api/reminders/{id:int}", E(reminder_update), methods=["PUT"]),
        Route("/api/reminders/{id:int}", E(reminder_delete), methods=["DELETE"]),
        Route("/api/routines", E(routine_create), methods=["POST"]),
        Route("/api/routines/{id:int}", E(routine_update), methods=["PUT"]),
        Route("/api/routines/{id:int}", E(routine_delete), methods=["DELETE"]),
        Route("/api/trackers", E(trackers), methods=["GET"]),
        Route("/api/trackers", E(tracker_create), methods=["POST"]),
        Route("/api/trackers/{id:int}", E(tracker_update), methods=["PUT"]),
        Route("/api/trackers/{id:int}", E(tracker_delete), methods=["DELETE"]),
        Route("/api/trackers/{id:int}/log", E(tracker_log), methods=["POST"]),
        Route("/api/trackers/{id:int}/undo", E(tracker_undo), methods=["POST"]),
        Route("/api/lists", E(lists), methods=["GET"]),
        Route("/api/lists", E(list_create), methods=["POST"]),
        Route("/api/lists/{id:int}", E(list_update), methods=["PUT"]),
        Route("/api/lists/{id:int}", E(list_delete), methods=["DELETE"]),
        Route("/api/lists/{id:int}/items", E(item_create), methods=["POST"]),
        Route("/api/lists/{id:int}/clear", E(list_clear), methods=["POST"]),
        Route("/api/items/{id:int}", E(item_update), methods=["PUT"]),
        Route("/api/items/{id:int}", E(item_delete), methods=["DELETE"]),
        Route("/api/memory", E(memory), methods=["GET"]),
        Route("/api/memory/{kind:str}", E(memory_create), methods=["POST"]),
        Route("/api/memory/{kind:str}/{id:int}", E(memory_update), methods=["PUT"]),
        Route("/api/memory/{kind:str}/{id:int}", E(memory_delete), methods=["DELETE"]),
        Route("/api/approvals", E(approvals)),
        Route("/api/approvals/{id:int}/approve", E(approve), methods=["POST"]),
        Route("/api/approvals/{id:int}/deny", E(deny), methods=["POST"]),
        Route("/api/history", E(history)),
        Route("/api/chat", E(chat), methods=["POST"]),
        Route("/api/voice", E(voice), methods=["POST"]),
        Route("/api/clips/{cid:str}", E(clip_text)),
        Route("/api/clips/{cid:str}/audio", E(clip_audio)),
        Route("/api/ringtone", E(ringtone)),
        Route("/api/room/{rid:str}/events", E(room_events)),
        Route("/api/room/{rid:str}/audio", E(room_audio), methods=["POST"]),
        Route("/api/room/{rid:str}/played", E(room_played), methods=["POST"]),
        Route("/api/room/{rid:str}/interrupt", E(room_interrupt), methods=["POST"]),
        Route("/api/room/{rid:str}/listen", E(room_listen), methods=["POST"]),
        Route("/health", E(health, public=True)),
        Route("/", index_page),
        Route("/app.js", static("app.js", "text/javascript")),
        Route("/style.css", static("style.css", "text/css")),
        Route("/sw.js", static("sw.js", "text/javascript")),
        Route("/manifest.webmanifest", static("manifest.webmanifest", "application/manifest+json")),
        Route("/icon.svg", static("icon.svg", "image/svg+xml")),
        Route("/room-worklet.js", static("room-worklet.js", "text/javascript")),
    ]
    app = Starlette(routes=routes)
    app.state.service = svc
    return app


async def serve_web(jarvis, stt=None, tts=None, hub=None, satellites=None) -> None:
    """Run the web app inside an existing asyncio loop (alongside the scheduler and rooms)."""
    import uvicorn

    s = jarvis.settings
    if not s.web_password:
        log.info("Web app is off: set WEB_PASSWORD in .env to turn it on.")
        return
    config = uvicorn.Config(create_web_app(jarvis, stt, tts, hub, satellites), host=s.host, port=s.port,
                            log_level="warning", proxy_headers=True, forwarded_allow_ips="*",
                            # An open hands-free tab keeps a stream open forever; without a limit a
                            # restart waits on it until systemd gives up (about 90 s).
                            timeout_graceful_shutdown=3)
    log.info("Web app on http://%s:%s", s.host, s.port)
    try:
        await uvicorn.Server(config).serve()
    except SystemExit:  # e.g. the port is taken: keep the rest of Jarvis running
        log.error("The web app couldn't start on port %s (is something else using it?)", s.port)
