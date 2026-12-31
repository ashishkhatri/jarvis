"""Checks from outside the house: the phone runs them over cellular (so they really come from the
internet, not from inside your network) and Jarvis hands each result to an Uptime Kuma push monitor.

    OUTSIDE_CHECKS=Plex|http://203.0.113.7:32400/identity|machineIdentifier|http://192.168.1.60:3001/api/push/abc123?status=up&msg=OK&ping=

One check per entry, entries separated by ';':  name | URL | text the page must contain (optional) | Kuma push URL.
The push URL is pasted as Uptime Kuma shows it; its query string is replaced with the result.
"""
from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass

from .http import HttpError, request_json

log = logging.getLogger(__name__)
EVERY_MINUTES = 15


@dataclass
class Check:
    name: str
    url: str
    expect: str
    push: str


def parse(value: str) -> list[Check]:
    checks = []
    for entry in (value or "").split(";"):
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) < 4 or not parts[0] or not parts[1].startswith(("http://", "https://")):
            if entry.strip():
                log.warning("OUTSIDE_CHECKS: can't read %r (want name|URL|expected text|Kuma push URL)", entry.strip())
            continue
        checks.append(Check(parts[0], parts[1], parts[2], parts[3]))
    return checks


def push_url(base: str, ok: bool, msg: str, ms: int | None) -> str:
    parts = urllib.parse.urlsplit(base)
    query = urllib.parse.urlencode({"status": "up" if ok else "down", "msg": msg[:200],
                                    "ping": "" if ms is None else str(int(ms))})
    return urllib.parse.urlunsplit(parts._replace(query=query))


class OutsideChecks:
    def __init__(self, settings):
        self.checks = parse(getattr(settings, "outside_checks", ""))
        self.request = request_json

    def for_phone(self) -> dict:
        """What the phone runs. The push URLs stay here."""
        return {"every_minutes": EVERY_MINUTES,
                "checks": [{"name": c.name, "url": c.url, "expect": c.expect} for c in self.checks]}

    async def report(self, result: dict) -> str:
        check = next((c for c in self.checks if c.name == result.get("name")), None)
        if check is None:
            return "unknown check"
        if result.get("skipped"):   # no cellular right now: say nothing; Kuma flags it if it lasts
            log.info("outside check %s skipped: %s", check.name, result.get("detail", ""))
            return "skipped"
        ok = bool(result.get("ok"))
        detail = str(result.get("detail") or ("OK" if ok else "failed"))
        ms = result.get("ms")
        msg = f"{detail} (from the phone over cellular)"
        log.info("outside check %s: %s %s", check.name, "up" if ok else "DOWN", detail)
        try:
            await self.request("GET", push_url(check.push, ok, msg, ms), {}, timeout=10)
        except HttpError as exc:
            log.warning("outside check %s: couldn't reach Uptime Kuma: %s", check.name, exc)
            return f"couldn't reach Uptime Kuma: {exc}"
        return "up" if ok else "down"
