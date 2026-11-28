"""Joining calls, and staying out of the way while you're on one.

- join_meeting: finds the Zoom/Teams/Meet link on a calendar event and opens it (Zoom links
  go straight to the Zoom app). Jarvis then goes quiet.
- MicPause: while another app is using the microphone (Zoom, Teams, Discord...), Jarvis stops
  listening and holds his announcements; he comes back when the mic is free again.
  Detection uses Windows' own "app is using your microphone" records (the same ones behind
  the privacy icon in the taskbar). On other systems it only pauses for joined meetings.
"""

from __future__ import annotations

import logging
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

_LINK = re.compile(r"https?://[^\s<>\"')]+", re.I)
_MEETING_HOSTS = ("zoom.us", "teams.microsoft.com", "teams.live.com", "meet.google.com", "webex.com")

# How long after joining to stay quiet even if the meeting app hasn't picked up the mic yet.
JOIN_GRACE_SECONDS = 180


def find_meeting_link(*texts: str) -> str | None:
    for text in texts:
        for url in _LINK.findall(text or ""):
            if any(h in url.lower() for h in _MEETING_HOSTS):
                return url.rstrip(".,;")
    return None


def event_call_link(location: str, notes: str) -> str | None:
    """The event's call link: the first Zoom/Teams/Meet link in its location or notes."""
    return find_meeting_link(location, notes)


def zoom_app_url(url: str) -> str | None:
    """https://x.zoom.us/j/123?pwd=abc -> zoommtg://x.zoom.us/join?action=join&confno=123&pwd=abc"""
    u = urlparse(url)
    if "zoom.us" not in u.netloc.lower():
        return None
    m = re.search(r"/(?:j|w|s|wc/join)/(\d+)", u.path)
    if not m:
        return None
    pwd = parse_qs(u.query).get("pwd", [None])[0]
    out = f"zoommtg://{u.netloc}/join?action=join&confno={m.group(1)}"
    return out + (f"&pwd={pwd}" if pwd else "")


def _zoom_installed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "zoommtg"))
        return True
    except OSError:
        return False


def open_url(url: str) -> None:
    if sys.platform == "win32":
        import os

        os.startfile(url)  # noqa: S606 - opening a link the user asked to open
    else:
        import webbrowser

        webbrowser.open(url)


def launch_meeting(url: str) -> str:
    """Open a meeting link; returns which app it went to."""
    app_url = zoom_app_url(url)
    if app_url and _zoom_installed():
        open_url(app_url)
        return "the Zoom app"
    open_url(url)
    return "your browser"


# --- is another app using the mic? --------------------------------------------
_MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def apps_using_mic() -> list[str]:
    """Names of other apps using the microphone right now (Windows only; [] elsewhere)."""
    if sys.platform != "win32":
        return []
    import winreg

    me = sys.executable.lower().replace("\\", "#")
    busy: list[str] = []

    def walk(key, path: str, depth: int) -> None:
        try:
            stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
            start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
            name = path.rsplit("#", 1)[-1]
            if stop == 0 and start and "python" not in name.lower() and path.lower() != me:
                busy.append(name)
        except OSError:
            pass
        if depth == 0:
            return
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(key, sub) as child:
                    walk(child, sub, depth - 1)
            except OSError:
                continue

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MIC_KEY) as root:
            walk(root, "", 2)  # packaged apps one level down, desktop apps under NonPackaged
    except OSError:
        return []
    return busy


class MicPause:
    """Decides whether Jarvis should be quiet because you're on a call."""

    def __init__(self, detector=apps_using_mic, clock=time.monotonic, ignore: tuple[str, ...] = (),
                 enabled: bool = True):
        self.detector = detector
        self.ignore = tuple(i.lower() for i in ignore if i)
        self.enabled = enabled
        self.discord = None          # discord.DiscordMute: Discord counts only while you're unmuted
        self.busy: list[str] = []    # apps holding the mic at the last check (after ignores)
        self.poked = False           # set from other threads to make the room re-check right away
        self.clock = clock
        self.paused = False
        self.reason = ""
        self._joined_at: float | None = None
        self._seen_busy = False

    def poke(self) -> None:
        """Something changed (e.g. you muted Discord): re-check now rather than in 2 seconds."""
        self.poked = True

    def joined(self, what: str = "a meeting") -> None:
        """Called when Jarvis opens a meeting: go quiet now, before the app grabs the mic."""
        self.paused, self.reason = True, what
        self._joined_at = self.clock()
        self._seen_busy = False

    def check(self) -> bool | None:
        """Poll the mic. Returns True on pausing, False on resuming, None if unchanged."""
        self.poked = False
        busy = [b for b in (self.detector() if self.enabled else [])
                if not any(i in b.lower() for i in self.ignore)
                and not ("discord" in b.lower() and self.discord is not None and self.discord.muted)]
        self.busy = busy
        was = self.paused
        if busy:
            self._seen_busy = True
            self.paused, self.reason = True, self.reason if self._joined_at else ", ".join(busy)
        elif self._joined_at is not None and not self._seen_busy \
                and self.clock() - self._joined_at < JOIN_GRACE_SECONDS:
            self.paused = True  # the meeting app hasn't opened the mic yet
        else:
            self.paused, self.reason, self._joined_at = False, "", None
        if self.paused != was:
            return self.paused
        return None


def register_meeting_tools(registry, memory, pause: MicPause) -> None:
    from .events import get_event, occurrences

    @registry.register(
        "join_meeting",
        "Join a video call (Zoom, Teams, Meet) from the calendar: opens the link on the PC, "
        "then you go quiet until the call ends. Without an event_id, joins the meeting that's on "
        "now or starting within 15 minutes. Call it every time the user asks to join, even "
        "if you joined before.",
        {"type": "object", "properties": {"event_id": {"type": "integer"}}},
    )
    def join_meeting(ctx, event_id: int | None = None) -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        now = datetime.now(tz)
        if event_id is None:
            soon = [o for o in occurrences(memory, now, now + timedelta(minutes=15), tz) if not o.all_day]
            candidates = []
            for o in soon:
                row = get_event(memory, o.event_id)
                if event_call_link(row["location"], row["notes"]):
                    candidates.append(row)
            if not candidates:
                return "There's no meeting with a call link on now or in the next 15 minutes."
            row = candidates[0]
        else:
            row = get_event(memory, event_id)
            if row is None:
                return f"No event #{event_id}."
        url = event_call_link(row["location"], row["notes"])
        if not url:
            return f"{row['title']} has no Zoom, Teams or Meet link."
        app = launch_meeting(url)
        pause.joined(row["title"])
        log.info("Joined %r via %s; pausing until the call ends", row["title"], app)
        return (f"Opened {row['title']} in {app}. You'll stay quiet until the call is over. "
                "Tell the user briefly that you're connecting them and will be quiet till they're done.")

