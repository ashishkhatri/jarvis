"""Directions and drive times, from Jarvis Maps on your own server (ct/maps.sh).

Set MAPS_ROUTING_URL (Valhalla, e.g. http://192.168.1.70:8002) and MAPS_ADDRESS_URL (Nominatim,
e.g. http://192.168.1.70:8088). Both run at home on OpenStreetMap data, so where you go never
leaves the house.

- Places you name ("home", "Julie's office") are saved here and used before any lookup.
- Drive time and directions start from home unless you say otherwise. Directions also go to
  your phone as a geo: link, which opens in whichever maps app you pick.
- Leave-by reminders: calendar events with an address get a heads-up LEAVE_BY_HEADS_UP minutes
  before you need to leave (drive time now, plus LEAVE_BY_BUFFER minutes to park and walk in).
  It assumes you leave from home.
- Live traffic goes into Valhalla's traffic file on the maps server (a later step); drive times
  use it as soon as it's there, with no change here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from .http import HttpError, request_json
from .tools import ToolContext

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,           -- what you call it: Home, Julie's office
    address TEXT NOT NULL,        -- as found
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    created TEXT NOT NULL
);
"""
VIRTUAL = re.compile(r"https?://|zoom|teams|meet\.google|webex|virtual|online|phone call|^call\b", re.I)
GEO_CACHE_DAYS = 30
LEAVE_CHECK_EVERY = 5 * 60


class MapsError(Exception):
    pass


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    address: str = ""
    saved: bool = False


@dataclass
class Route:
    seconds: float
    miles: float
    via: str          # the road most of it is on, e.g. "TX 288 North"
    turns: list[str]  # Valhalla's instructions


def ensure_schema(memory) -> None:
    with memory._lock:
        memory._db.executescript(SCHEMA)
        memory._db.commit()


def _key(name: str) -> str:
    # "Julie's office", "julies office" and "Julie’s office" are the same place (speech drops apostrophes)
    n = re.sub(r"[^a-z0-9 ]+", " ", re.sub(r"['\u2019]", "", name.lower())).strip()
    n = re.sub(r"^(the|my|our)\s+", "", n)
    return " ".join(n.split())


def minutes_text(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h, m = divmod(m, 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minute{'s' if m != 1 else ''}" if m else "")


def clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


def geo_link(p: Place) -> str:
    """Opens the place in whichever maps app the phone uses (Organic Maps, Google Maps...)."""
    label = quote(p.name or p.address or "Destination")
    return f"geo:{p.lat:.6f},{p.lon:.6f}?q={p.lat:.6f},{p.lon:.6f}({label})"


class Maps:
    def __init__(self, settings, memory):
        self.routing_url = (getattr(settings, "maps_routing_url", "") or "").rstrip("/")
        self.address_url = (getattr(settings, "maps_address_url", "") or "").rstrip("/")
        # Live traffic runs beside Valhalla (maps-traffic.py, port 8003); it needs to know where home is.
        self.traffic_url = (getattr(settings, "maps_traffic_url", "") or "").rstrip("/") or \
            (re.sub(r":\d+$", ":8003", self.routing_url) if self.routing_url else "")
        self._area_sent: tuple | None = None
        self.tz = ZoneInfo(getattr(settings, "timezone", "") or "UTC")
        self.memory = memory
        self.request = request_json      # replaced in tests
        self.push = None                 # async (text, link) -> None; cli sets it when there's a phone
        if self.enabled:
            ensure_schema(memory)

    @property
    def enabled(self) -> bool:
        return bool(self.routing_url and self.address_url)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    # --- places -----------------------------------------------------------------------------
    def saved(self, name: str) -> Place | None:
        k = _key(name)
        for r in self.memory._query("SELECT * FROM places ORDER BY id"):
            if _key(r["name"]) == k:
                return Place(r["name"], r["lat"], r["lon"], r["address"], True)
        return None

    def all_saved(self) -> list[Place]:
        return [Place(r["name"], r["lat"], r["lon"], r["address"], True)
                for r in self.memory._query("SELECT * FROM places ORDER BY name")]

    def save(self, name: str, p: Place) -> Place:
        name = " ".join(name.split())
        with self.memory._lock:
            self.memory._db.execute("DELETE FROM places WHERE lower(name) = lower(?)", (name,))
            self.memory._db.execute("INSERT INTO places(name, address, lat, lon, created) VALUES (?, ?, ?, ?, ?)",
                                    (name, p.address, p.lat, p.lon, datetime.now(timezone.utc).isoformat()))
            self.memory._db.commit()
        return Place(name, p.lat, p.lon, p.address, True)

    def forget(self, name: str) -> bool:
        p = self.saved(name)
        if p:
            self.memory._exec("DELETE FROM places WHERE name = ?", (p.name,))
        return p is not None

    def home(self) -> Place | None:
        return self.saved("home")

    # --- lookups ----------------------------------------------------------------------------
    async def _get(self, base: str, path: str, params: dict | None = None, body=None, timeout: float = 15):
        url = base + path + ("?" + urlencode(params) if params else "")
        try:
            _, data = await self.request("POST" if body is not None else "GET", url, {}, body, timeout=timeout)
        except HttpError as exc:
            raise MapsError(str(exc)) from exc
        return data

    async def find(self, text: str, limit: int = 3) -> list[Place]:
        """Places matching what was said: a saved place first, else an address lookup near home."""
        text = (text or "").strip()
        if not text:
            return []
        p = self.saved(text)
        if p:
            return [p]
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", text)
        if m:
            return [Place(text, float(m.group(1)), float(m.group(2)), text)]
        params = {"q": text, "format": "jsonv2", "limit": limit, "addressdetails": 0}
        home = self.home()
        if home:   # prefer what's near home, without ruling out the rest
            params["viewbox"] = f"{home.lon - 0.8:.4f},{home.lat + 0.6:.4f},{home.lon + 0.8:.4f},{home.lat - 0.6:.4f}"
        found = await self._get(self.address_url, "/search", params) or []
        out = []
        for f in found:
            name = f.get("name") or f.get("display_name", "").split(",")[0]
            out.append(Place(name, float(f["lat"]), float(f["lon"]), f.get("display_name", "")))
        return out

    async def place(self, text: str) -> Place:
        found = await self.find(text, limit=1)
        if not found:
            raise MapsError(f"I couldn't find {text!r} on the map")
        return found[0]

    async def share_home(self) -> None:
        """Tell the traffic service where home is, so it fetches traffic for that area (once per change)."""
        home = self.home()
        if not home or not self.traffic_url or self._area_sent == (home.lat, home.lon):
            return
        try:
            await self._get(self.traffic_url, "/area", {"lat": f"{home.lat:.5f}", "lon": f"{home.lon:.5f}"}, timeout=3)
            self._area_sent = (home.lat, home.lon)
        except Exception as exc:   # traffic is optional; directions work without it
            log.info("maps: traffic service not reachable (%s)", exc)

    async def route(self, a: Place, b: Place, depart: datetime | None = None) -> Route:
        await self.share_home()
        when = {"type": 0} if depart is None else \
            {"type": 1, "value": depart.astimezone(self.tz).strftime("%Y-%m-%dT%H:%M")}
        body = {"locations": [{"lat": a.lat, "lon": a.lon}, {"lat": b.lat, "lon": b.lon}],
                "costing": "auto", "units": "miles", "date_time": when, "language": "en-US"}
        data = await self._get(self.routing_url, "/route", body=body)
        trip = (data or {}).get("trip")
        if not trip:
            raise MapsError("no route found")
        s = trip["summary"]
        maneuvers = [m for leg in trip["legs"] for m in leg["maneuvers"]]
        miles_on: dict[str, float] = {}
        for m in maneuvers:
            names = m.get("street_names") or []
            if names:
                miles_on[names[0]] = miles_on.get(names[0], 0.0) + float(m.get("length", 0))
        via = max(miles_on, key=miles_on.get) if miles_on else ""
        return Route(float(s["time"]), float(s["length"]), via, [m["instruction"] for m in maneuvers])

    async def cached_place(self, text: str) -> Place | None:
        """For calendar addresses, looked up once a month at most (None = not on the map)."""
        key = "maps_geo:" + _key(text)
        raw = self.memory.get(key)
        if raw:
            v = json.loads(raw)
            if time.time() - v["at"] < GEO_CACHE_DAYS * 86400:
                return Place(v["name"], v["lat"], v["lon"], v.get("address", "")) if v.get("lat") is not None else None
        found = await self.find(text, limit=1)
        p = found[0] if found else None
        self.memory.put(key, json.dumps({"at": time.time(), "name": p.name if p else "", "lat": p.lat if p else None,
                                         "lon": p.lon if p else None, "address": p.address if p else ""}))
        return p


def register_maps_tools(registry, maps: Maps) -> None:
    if not maps.enabled:
        return

    def failed(exc) -> str:
        return f"Jarvis Maps couldn't do that ({exc}). Say so; don't guess."

    async def ends(origin: str, destination: str) -> tuple[Place, Place] | str:
        if not origin or _key(origin) == "home":
            start = maps.home()
            if not start:
                return ("I don't know where home is yet. Ask the user for their home address, then save it "
                        "with save_place (name 'Home') and try again.")
        else:
            start = await maps.place(origin)
        found = await maps.find(destination)
        if not found:
            return f"Nothing called {destination!r} on the map. Ask for an address or a nearby landmark."
        return start, found[0]    # the lookup ranks places near home first

    @registry.register(
        "drive_time",
        "How long it takes to drive somewhere, and how far, from Jarvis Maps (your own map server). "
        "From home unless an origin is given. 'leave_at' (local YYYY-MM-DDTHH:MM) for a later trip.",
        {"type": "object", "properties": {
            "destination": {"type": "string", "description": "a saved place ('Julie's office'), a business or an address"},
            "origin": {"type": "string"},
            "leave_at": {"type": "string"},
        }, "required": ["destination"]},
    )
    async def drive_time(ctx: ToolContext, destination: str, origin: str = "", leave_at: str = "") -> str:
        try:
            got = await ends(origin, destination)
            if isinstance(got, str):
                return got
            a, b = got
            depart = None
            if leave_at:
                local = datetime.fromisoformat(leave_at.strip().replace(" ", "T"))
                depart = local if local.tzinfo else local.replace(tzinfo=maps.tz)
            r = await maps.route(a, b, depart)
        except ValueError:
            return "leave_at must be YYYY-MM-DDTHH:MM."
        except MapsError as exc:
            return failed(exc)
        start = depart or maps.now()
        arrive = start + timedelta(seconds=r.seconds)
        where = b.address or b.name
        return (f"{a.name} to {b.name} ({where}): {minutes_text(r.seconds)}, {r.miles:.1f} miles"
                + (f", mostly on {r.via}" if r.via else "") + f". Leaving {'now' if not depart else 'at ' + clock(depart)}"
                f", arriving about {clock(arrive)}.")

    @registry.register(
        "directions",
        "Directions somewhere ('take me to the dentist', 'directions to H-E-B', 'take me home'): a short "
        "summary to say, and a link sent to the user's phone that opens their maps app at the place. "
        "From home unless an origin is given.",
        {"type": "object", "properties": {
            "destination": {"type": "string"}, "origin": {"type": "string"},
        }, "required": ["destination"]},
    )
    async def directions(ctx: ToolContext, destination: str, origin: str = "") -> str:
        try:
            got = await ends(origin, destination)
            if isinstance(got, str):
                return got
            a, b = got
            r = await maps.route(a, b)
        except MapsError as exc:
            return failed(exc)
        summary = (f"{b.name}: {minutes_text(r.seconds)}, {r.miles:.1f} miles"
                   + (f", mostly on {r.via}" if r.via else "") + ".")
        sent = ""
        if maps.push:
            try:
                await maps.push(f"Directions to {b.name}: {minutes_text(r.seconds)}, {r.miles:.1f} mi", geo_link(b))
                sent = " Sent to the phone: tapping it opens the maps app."
            except Exception as exc:   # the summary still stands
                log.info("Couldn't send directions to the phone: %s", exc)
                sent = " (Couldn't send it to the phone.)"
        else:
            sent = " (No phone set up for notifications, so nothing was sent.)"
        first = " ".join(r.turns[:3])
        return f"{summary}{sent} First steps: {first}"

    @registry.register(
        "save_place",
        "Remember a place by name for directions and drive times ('home is 123 Main St', 'save "
        "Julie's office as 456 Oak Ave'). Looks the address up on the map first.",
        {"type": "object", "properties": {
            "name": {"type": "string", "description": "what the user calls it: Home, Julie's office"},
            "address": {"type": "string"},
        }, "required": ["name", "address"]},
    )
    async def save_place(ctx: ToolContext, name: str, address: str) -> str:
        try:
            found = await maps.find(address, limit=1)
        except MapsError as exc:
            return failed(exc)
        if not found:
            return f"I couldn't find {address!r} on the map. Ask for the full address with the city."
        p = maps.save(name, found[0])
        await maps.share_home()   # live traffic covers the area around home
        return f"Saved {p.name}: {p.address or address}."

    @registry.register(
        "places",
        "The places saved for directions (name and address), or forget one.",
        {"type": "object", "properties": {"forget": {"type": "string", "description": "a saved place's name"}},
         "required": []},
    )
    async def places(ctx: ToolContext, forget: str = "") -> str:
        if forget:
            return f"Forgot {forget}." if maps.forget(forget) else f"No saved place called {forget}."
        saved = maps.all_saved()
        if not saved:
            return "No places saved yet."
        return "Saved places:\n" + "\n".join(f"- {p.name}: {p.address}" for p in saved)


def leave_key(event_id: int, start: datetime) -> str:
    """Where the leave-by worked out for one occurrence is kept (the scheduler writes it)."""
    return f"maps_leave:{event_id}:{start.strftime('%Y-%m-%dT%H:%M')}"


def leave_by_info(memory, event_id: int, start: datetime) -> dict | None:
    """{"leave": "3:58 PM", "minutes": 24, "link": "geo:..."} if a leave-by has been worked out."""
    raw = memory.get(leave_key(event_id, start))
    if not raw:
        return None
    v = json.loads(raw)
    if "leave" not in v:
        return None
    return {"leave": clock(datetime.fromisoformat(v["leave"])), "minutes": max(1, round(v["seconds"] / 60)),
            "link": v.get("link", "")}


async def briefing_lines(maps: Maps, occurrences_today) -> list[str]:
    """For the morning briefing: when to leave for today's events with an address (traffic as
    the map knows it for that time; the heads-up later uses the drive time then)."""
    home = maps.home()
    if not maps.enabled or not home:
        return []
    out = []
    for o in occurrences_today:
        if o.paused or o.all_day or not (o.location or "").strip() or VIRTUAL.search(o.location):
            continue
        try:
            dest = await maps.cached_place(o.location)
            if dest is None:
                continue
            r = await maps.route(home, dest, depart=o.start - timedelta(minutes=30))
        except MapsError:
            continue
        if r.seconds < 180:
            continue
        leave = o.start - timedelta(seconds=r.seconds) - timedelta(minutes=5)
        out.append(f"- Leave around {clock(leave)} for {o.title} at {clock(o.start)} "
                   f"({minutes_text(r.seconds)} from home)")
    return out


class LeaveBy:
    """From the scheduler: for calendar events with an address in the next few hours, say when to
    leave, LEAVE_BY_HEADS_UP minutes before that (each occurrence once)."""

    def __init__(self, maps: Maps, settings, say, user_name: str):
        self.maps, self.say, self.user_name = maps, say, user_name
        self.heads_up = int(getattr(settings, "leave_by_heads_up", 10))
        self.buffer = int(getattr(settings, "leave_by_buffer", 5))
        self._next = 0.0
        self._task: asyncio.Task | None = None

    def tick(self) -> None:
        if not self.maps.enabled or (self._task and not self._task.done()) or time.monotonic() < self._next:
            return
        self._next = time.monotonic() + 60     # look every minute; routes only when one is near
        self._task = asyncio.ensure_future(self.check())

    async def check(self, now: datetime | None = None) -> list[str]:
        from .events import log_occurrence, logged, occurrences

        mem, said = self.maps.memory, []
        home = self.maps.home()
        if not home:
            return said
        now = now or self.maps.now()
        for o in occurrences(mem, now, now + timedelta(hours=4), self.maps.tz, kinds=("event",)):
            if o.paused or o.all_day or not (o.location or "").strip() or VIRTUAL.search(o.location):
                continue
            if o.start <= now or logged(mem, o.event_id, o.key, "leave"):
                continue
            key = leave_key(o.event_id, o.start)
            raw = mem.get(key)
            cached = json.loads(raw) if raw else None
            try:
                if cached and time.time() - cached["at"] < LEAVE_CHECK_EVERY:
                    seconds, link = cached["seconds"], cached.get("link", "")
                else:
                    dest = await self.maps.cached_place(o.location)
                    if dest is None:
                        log.info("Leave-by: %r isn't on the map", o.location)
                        log_occurrence(mem, o.event_id, o.key, "leave")   # don't keep trying
                        continue
                    seconds, link = (await self.maps.route(home, dest)).seconds, geo_link(Place(o.title, dest.lat, dest.lon))
                    leave_at = o.start - timedelta(seconds=seconds) - timedelta(minutes=self.buffer)
                    # (the Today page shows it too: see web.py)
                    mem.put(key, json.dumps({"at": time.time(), "seconds": seconds, "link": link,
                                             "leave": leave_at.isoformat()}))
            except MapsError as exc:
                log.info("Leave-by for %s failed: %s", o.title, exc)
                continue
            if seconds < 180:     # it's at home, or next door
                continue
            leave = o.start - timedelta(seconds=seconds) - timedelta(minutes=self.buffer)
            if now < leave - timedelta(minutes=self.heads_up):
                continue
            log_occurrence(mem, o.event_id, o.key, "leave")
            arrive = now + timedelta(seconds=seconds) if now > leave else leave + timedelta(seconds=seconds)
            if now >= leave:
                text = (f"Pardon me, {self.user_name}. You should leave now for {o.title}: it's "
                        f"{minutes_text(seconds)} away and starts at {clock(o.start)}.")
            else:
                mins = max(1, round((leave - now).total_seconds() / 60))
                text = (f"Pardon me, {self.user_name}. Leave in {mins} minute{'s' if mins != 1 else ''} for {o.title}: "
                        f"it's {minutes_text(seconds)} away, so you'd arrive about {clock(arrive)}.")
            said.append(text)
            await self.say(text)
            if self.maps.push and link:    # one tap on the phone opens the way there
                try:
                    await self.maps.push(f"Directions to {o.title}: {minutes_text(seconds)}", link)
                except Exception as exc:
                    log.info("Couldn't send directions for %s: %s", o.title, exc)
        return said
