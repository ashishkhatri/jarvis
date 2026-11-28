"""Push notifications to your phone through a self-hosted ntfy server.

Reminders, event heads-ups, the briefing and approval requests go to the ntfy app on your
phone as well as being spoken in the room, so they reach you when you're out.

.env:
  NTFY_URL=https://ntfy.example.com     your ntfy server
  NTFY_TOPIC=jarvis-ashish              the topic your phone subscribes to
  NTFY_TOKEN=tk_...                     an access token for that topic (ntfy token add)
  WEB_PUBLIC_URL=https://jarvis.example.com   so a tap on a notification opens Jarvis
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, url: str, topic: str, token: str = "", public_url: str = "", sender=None):
        self.url = url.rstrip("/")
        self.topic = topic
        self.token = token
        self.public_url = public_url.rstrip("/")
        self.sender = sender or self._send  # replaced in tests

    def _send(self, payload: dict) -> None:
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "Jarvis"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - the user's own server
            r.read()

    async def push(self, message: str, title: str = "Jarvis", tags: list[str] | None = None,
                   priority: int = 3, page: str = "") -> bool:
        payload = {"topic": self.topic, "title": title, "message": message, "priority": priority}
        if tags:
            payload["tags"] = tags
        if self.public_url:
            payload["click"] = f"{self.public_url}/{('#' + page) if page else ''}"
        try:
            await asyncio.to_thread(self.sender, payload)
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.warning("Push notification failed: %s", exc)
            return False

    async def announcement(self, text: str) -> None:
        await self.push(text, tags=["bell"])

    async def approval(self, approval_id: int, tool_name: str, args: dict) -> None:
        what = tool_name.replace("_", " ")
        detail = ", ".join(f"{k}: {v}" for k, v in args.items())
        await self.push(f"Approve {what}? ({detail})", title="Jarvis needs your OK", tags=["warning"],
                        priority=4, page="approvals")


def make_notifier(settings) -> Notifier | None:
    if not (settings.ntfy_url and settings.ntfy_topic):
        return None
    return Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token, settings.web_public_url)
