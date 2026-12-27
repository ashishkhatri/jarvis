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
from datetime import datetime
import base64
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
        self.file_sender = None             # replaced in tests
        self.voice = None                   # async text -> WAV bytes, for voice clips
        self.clips = None                   # Clips store: a tap opens Jarvis and plays the message

    def _send(self, payload: dict) -> None:
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "Jarvis"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - the user's own server
            r.read()

    def _send_file(self, headers: dict, data: bytes) -> None:
        req = urllib.request.Request(f"{self.url}/{self.topic}", data=data, method="PUT",
                                     headers={"User-Agent": "Jarvis", **headers})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - the user's own server
            r.read()

    @staticmethod
    def _header(text: str) -> str:
        """Headers must be plain ASCII; ntfy decodes RFC 2047 for anything else."""
        try:
            text.encode("ascii")
            return text.replace("\n", " ")
        except UnicodeEncodeError:
            return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="

    async def push_with_audio(self, message: str, audio: bytes, title: str = "Jarvis",
                              tags: list[str] | None = None, priority: int = 3, page: str = "") -> bool:
        """A notification with George's voice attached (tap it in ntfy to listen).

        Needs attachments enabled on the ntfy server (attachment-cache-dir); falls back to text."""
        headers = {"X-Title": self._header(title), "X-Message": self._header(message),
                   "X-Priority": str(priority), "X-Filename": "jarvis.wav"}
        if tags:
            headers["X-Tags"] = ",".join(tags)
        if self.public_url:
            headers["X-Click"] = f"{self.public_url}/{('#' + page) if page else ''}"
        try:
            await asyncio.to_thread(self.file_sender or self._send_file, headers, audio)
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.info("Voice clip push failed (%s); sending text only", exc)
            return await self.push(message, title, tags, priority, page)

    async def spoken_picture(self, message: str, image: bytes, title: str = "Jarvis",
                             tags: list[str] | None = None) -> bool:
        """A picture notification the phone reads out in Jarvis's voice: the picture is the attachment,
        and the voice clip is kept here and linked from the tap (#hear=), like a reminder's."""
        page = ""
        clip = await self.voice(message) if self.voice else None
        if clip and self.clips:
            try:
                page = "hear=" + self.clips.save(message, clip)
            except OSError as exc:
                log.info("Couldn't keep the voice clip (%s); the phone will use its own voice", exc)
        return await self.push_image(message, image, title, tags, page=page)

    async def push_image(self, message: str, image: bytes, title: str = "Jarvis", tags: list[str] | None = None,
                         priority: int = 4, page: str = "") -> bool:
        """A notification with a picture (the doorbell snapshot); falls back to text."""
        headers = {"X-Title": self._header(title), "X-Message": self._header(message),
                   "X-Priority": str(priority), "X-Filename": "door.jpg"}
        if self.public_url:
            headers["X-Click"] = f"{self.public_url}/{('#' + page) if page else ''}"
        if tags:
            headers["X-Tags"] = ",".join(tags)
        try:
            await asyncio.to_thread(self.file_sender or self._send_file, headers, image)
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.info("Picture push failed (%s); sending text only", exc)
            return await self.push(message, title, tags, priority, page)

    async def push(self, message: str, title: str = "Jarvis", tags: list[str] | None = None,
                   priority: int = 3, page: str = "", click: str = "") -> bool:
        """``click``: a link the tap opens instead of Jarvis (e.g. a geo: link for a maps app)."""
        payload = {"topic": self.topic, "title": title, "message": message, "priority": priority}
        if tags:
            payload["tags"] = tags
        if click:
            payload["click"] = click
        elif self.public_url:
            payload["click"] = f"{self.public_url}/{('#' + page) if page else ''}"
        try:
            await asyncio.to_thread(self.sender, payload)
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.warning("Push notification failed: %s", exc)
            return False

    async def announcement(self, text: str) -> None:
        clip = await self.voice(text) if self.voice else None
        if clip:
            page = ""
            if self.clips:
                try:
                    page = "hear=" + self.clips.save(text, clip)
                except OSError as exc:
                    log.info("Couldn't keep the voice clip (%s); the tap just opens Jarvis", exc)
            await self.push_with_audio(text, clip, tags=["bell"], page=page)
        else:
            await self.push(text, tags=["bell"])

    async def approval(self, approval_id: int, tool_name: str, args: dict) -> None:
        await self.push(approval_sentence(tool_name, args), title="Jarvis needs your OK", tags=["warning"],
                        priority=4, page="approvals")


def approval_sentence(tool_name: str, args: dict) -> str:
    """'Add "Meeting with Audra" to your calendar, Fri Dec 18 at 2 PM?' rather than raw arguments."""
    def when(value) -> str:
        try:
            at = datetime.fromisoformat(str(value))
        except ValueError:
            return str(value)
        if "T" not in str(value):
            return at.strftime("%a %b ") + str(at.day)
        return at.strftime("%a %b ") + str(at.day) + " at " + at.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    if tool_name == "add_event" and args.get("title"):
        where = f" at {args['location']}" if args.get("location") else ""
        return f"Add \u201c{args['title']}\u201d to your calendar, {when(args.get('start', ''))}{where}?"
    if tool_name == "set_reminder" and args.get("text"):
        return f"Remind you {when(args.get('when', ''))}: {args['text']}?"
    what = tool_name.replace("_", " ")
    detail = ", ".join(f"{k}: {v}" for k, v in args.items())
    return f"Approve {what}? ({detail})"


def make_notifier(settings) -> Notifier | None:
    if not (settings.ntfy_url and settings.ntfy_topic):
        return None
    return Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token, settings.web_public_url)
