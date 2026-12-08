"""Home Assistant: seeing and controlling the house.

Jarvis reads your devices, which room each is in, and their state from Home Assistant's
REST API, and puts a short summary in front of himself with every request, so "is the
garage door open?" or "what's the temperature upstairs?" are answered straight away.
control_home turns things on and off, dims lights, sets the thermostat, opens and closes
covers, locks doors, and activates scenes and scripts, for one device or a whole room
("turn off the living room lights"). Unlocking a door or opening a garage door or gate
waits for the user's OK.

Setup (.env): HA_URL=http://192.168.1.30:8123 and HA_TOKEN=<long-lived access token,
from your Home Assistant profile → Security>.
"""

from __future__ import annotations

import asyncio

import json
import logging
import re
import time
from datetime import datetime

from .http import HttpError, request_json
from .tools import ToolContext

log = logging.getLogger(__name__)

# What Jarvis shows and controls. Sensors are limited to the kinds people ask about.
CONTROLLABLE = {"light", "switch", "fan", "cover", "climate", "lock", "media_player", "scene", "script",
                "input_boolean", "vacuum", "humidifier", "water_heater"}
SENSOR_CLASSES = {"temperature", "humidity"}
BINARY_CLASSES = {"door", "garage_door", "window", "opening", "lock", "moisture", "smoke", "gas", "carbon_monoxide",
                  "motion", "occupancy", "presence", "safety", "tamper", "vibration"}
# Contact sensors often come without a door/window class (Ring and Z-Wave "intrusion" sensors).
_OPENING_WORDS = re.compile(r"door|window|gate|garage|intrusion|contact|entry", re.I)
NAMES_KEY = "ha_device_names"
RISKY_COVERS = {"garage", "gate", "door"}

# How people refer to device types.
DOMAIN_WORDS = {
    "light": {"light", "lights", "lamp", "lamps", "bulb", "bulbs"},
    "switch": {"switch", "switches", "plug", "plugs", "outlet", "outlets"},
    "fan": {"fan", "fans"},
    "cover": {"blind", "blinds", "shade", "shades", "curtain", "curtains", "garage", "gate", "cover", "covers"},
    "climate": {"thermostat", "heat", "heating", "ac", "air", "conditioning", "hvac", "climate"},
    "lock": {"lock", "locks", "deadbolt"},
    "media_player": {"tv", "television", "speaker", "speakers", "music"},
    "scene": {"scene"},
    "script": {"script"},
    "vacuum": {"vacuum", "roomba", "robot"},
}
_FILLER = {"the", "a", "an", "all", "my", "our", "in", "on", "of", "please", "and", "turn", "switch", "set",
           "to", "room", "everything"}


def _words(text: str) -> set[str]:
    return {w.rstrip("s") if len(w) > 3 else w for w in re.findall(r"[a-z0-9]+", text.lower())}


class HomeAssistant:
    def __init__(self, settings, memory=None):
        self.settings = settings
        self.memory = memory
        self._states: tuple[float, list] = (0.0, [])
        self._areas: tuple[float, dict[str, str]] = (0.0, {})
        self.error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.ha_url and self.settings.ha_token)

    async def _call(self, method: str, path: str, body=None):
        url = self.settings.ha_url.rstrip("/") + path
        return (await request_json(method, url, {"Authorization": f"Bearer {self.settings.ha_token}"}, body,
                                   timeout=8))[1]

    async def states(self, fresh: bool = False) -> list[dict]:
        at, cached = self._states
        if fresh or time.monotonic() - at > 10:
            try:
                cached = await self._call("GET", "/api/states") or []
                self._states, self.error = (time.monotonic(), cached), None
            except HttpError as exc:
                self.error = str(exc)
                if not cached:
                    raise
        return cached

    async def areas(self) -> dict[str, str]:
        """entity_id -> area name, refreshed every 10 minutes (areas come from the template API)."""
        at, cached = self._areas
        if time.monotonic() - at < 600 and cached:
            return cached
        template = ("{% set ns = namespace(out={}) %}{% for a in areas() %}{% for e in area_entities(a) %}"
                    "{% set ns.out = dict(ns.out, **{e: area_name(a)}) %}{% endfor %}{% endfor %}{{ ns.out | tojson }}")
        try:
            raw = await self._call("POST", "/api/template", {"template": template})
            mapping = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (HttpError, ValueError) as exc:
            log.info("Home Assistant areas unavailable: %s", exc)
            mapping = cached
        self._areas = (time.monotonic(), mapping)
        return mapping

    # --- names the user gave devices ----------------------------------------------------
    def names(self) -> dict[str, str]:
        """entity_id -> the user's name for it ("Back door")."""
        try:
            return json.loads(self.memory.get(NAMES_KEY) or "{}") if self.memory else {}
        except ValueError:
            return {}

    def set_name(self, entity_id: str, name: str | None) -> None:
        names = self.names()
        # one name per device, and a name belongs to one device
        names = {e: n for e, n in names.items() if e != entity_id and (not name or n.lower() != name.lower())}
        if name:
            names[entity_id] = name.strip()
        self.memory.put(NAMES_KEY, json.dumps(names))

    async def devices(self) -> list[dict]:
        """The entities worth showing, with friendly names, rooms and states."""
        areas = await self.areas()
        named = self.names()
        out = []
        for s in await self.states():
            eid = s["entity_id"]
            domain = eid.split(".", 1)[0]
            attrs = s.get("attributes", {})
            cls = attrs.get("device_class")
            opening = domain == "binary_sensor" and bool(_OPENING_WORDS.search(f"{eid} {attrs.get('friendly_name', '')}"))
            if eid in named or domain in CONTROLLABLE or (domain == "sensor" and cls in SENSOR_CLASSES) or \
                    (domain == "binary_sensor" and (cls in BINARY_CLASSES or opening)):
                if s.get("state") in ("unavailable", "unknown") and domain not in CONTROLLABLE:
                    continue
                out.append({"id": eid, "domain": domain, "name": named.get(eid) or attrs.get("friendly_name") or eid,
                            "ha_name": attrs.get("friendly_name") or eid, "area": areas.get(eid, ""),
                            "state": s.get("state"), "class": cls, "attrs": attrs, "opening": opening,
                            "yours": eid in named})
        return out

    async def overnight_events(self, start, end) -> list[str]:
        """Doors, windows, locks and garage doors that opened between start and end, in words."""
        devices = [d for d in await self.devices()
                   if d["yours"] or d.get("opening") or d["domain"] in ("lock", "cover")
                   or (d["domain"] == "binary_sensor" and d["class"] in ("door", "garage_door", "window", "opening"))]
        if not devices:
            return []
        names = {d["id"]: d for d in devices}
        path = (f"/api/history/period/{start.isoformat()}?end_time={end.isoformat()}"
                f"&filter_entity_id={','.join(names)}&minimal_response&no_attributes")
        path = path.replace("+", "%2B")
        history = await self._call("GET", path) or []
        opened = {"binary_sensor": "on", "cover": "open", "lock": "unlocked"}
        out = []
        for series in history:
            if not series:
                continue
            eid = series[0].get("entity_id")
            d = names.get(eid)
            if not d:
                continue
            bad = opened.get(d["domain"])
            times = []
            for i, change in enumerate(series):
                when = change.get("last_changed")
                if i == 0 or not when:
                    continue  # the first entry is the state at the start, not a change
                if change.get("state") == bad:
                    times.append(datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(start.tzinfo))
            if times:
                verb = {"lock": "was unlocked", "cover": "opened"}.get(d["domain"], "opened")
                clock = lambda t: t.strftime("%I:%M %p").lstrip("0")
                out.append(f"{d['name']} {verb} {len(times)} time{'s' if len(times) > 1 else ''} overnight"
                           f" (first at {clock(times[0])})" if len(times) > 1 else f"{d['name']} {verb} at {clock(times[0])}")
        return out

    # --- words for the model ---------------------------------------------------------
    @staticmethod
    def state_text(d: dict) -> str:
        a, st, dom = d["attrs"], d["state"], d["domain"]
        if dom == "light" and st == "on" and a.get("brightness") is not None:
            return f"on {round(a['brightness'] / 2.55)}%"
        if dom == "climate":
            cur, target = a.get("current_temperature"), a.get("temperature")
            return f"{st}" + (f", set to {target}°" if target is not None else "") + (f", now {cur}°" if cur is not None else "")
        if dom == "sensor":
            return f"{st}{a.get('unit_of_measurement', '')}"
        if dom == "binary_sensor":
            if d.get("opening") and d["class"] not in ("lock", "motion", "occupancy", "presence"):
                return "open" if st == "on" else "closed"
            on, off = {"door": ("open", "closed"), "garage_door": ("open", "closed"), "window": ("open", "closed"),
                       "opening": ("open", "closed"), "lock": ("unlocked", "locked"), "motion": ("motion", "clear"),
                       "occupancy": ("occupied", "clear"), "presence": ("home", "away"),
                       "moisture": ("WET", "dry"), "smoke": ("SMOKE", "clear"), "gas": ("GAS", "clear"),
                       "carbon_monoxide": ("CO DETECTED", "clear")}.get(d["class"], ("on", "off"))
            return on if st == "on" else off
        if dom == "media_player" and st == "playing" and a.get("media_title"):
            return f"playing {a['media_title']}"
        if dom in ("scene", "script"):
            return ""
        return st

    async def context_block(self, limit_chars: int = 3000) -> str | None:
        """Rooms and what's in them, for the context. None when Home Assistant isn't set up."""
        if not self.enabled:
            return None
        try:
            devices = await self.devices()
        except HttpError as exc:
            return f"Home Assistant: can't reach it right now ({exc})."
        yours = [d for d in devices if d["yours"]]
        head = ""
        if yours:
            head = "Your names for devices (use these when the user says them):\n" + "\n".join(
                f"- {d['name']} = {d['id']}: {self.state_text(d) or d['state']}" for d in yours) + "\n"
        rooms: dict[str, list[str]] = {}
        for d in devices:
            st = self.state_text(d)
            rooms.setdefault(d["area"] or "No room", []).append(f"{d['name']} ({d['domain']}{', ' + st if st else ''})")
        lines = [f"- {room}: " + "; ".join(items) for room, items in sorted(rooms.items(), key=lambda r: r[0] == "No room")]
        text = "\n".join(lines)
        if len(text) > limit_chars:
            text = text[:limit_chars].rsplit("\n", 1)[0] + "\n- (more devices: use home_status to look them up)"
        return "Home (Home Assistant; live states, control_home to change them):\n" + head + text

    # --- finding what the user means ---------------------------------------------------
    async def resolve(self, target: str, domain_hint: str | None = None) -> tuple[list[dict], str]:
        """(devices, how they were picked) for words like 'living room lights' or 'the garage door'."""
        devices = await self.devices()
        if any(d["id"] == target for d in devices):
            return [d for d in devices if d["id"] == target], "exact"
        said = " ".join(sorted(_words(target) - _FILLER))
        mine = [d for d in devices if d["yours"] and " ".join(sorted(_words(d["name"]) - _FILLER)) == said]
        if mine:
            return mine, "exact"
        words = _words(target) - _FILLER
        domains = {dom for dom, ws in DOMAIN_WORDS.items() if words & {w.rstrip("s") if len(w) > 3 else w for w in ws}}
        if domain_hint:
            domains = domains or {domain_hint}
        rooms = {d["area"] for d in devices if d["area"] and _words(d["area"]) <= words}
        room = max(rooms, key=len) if rooms else None
        pool = [d for d in devices if (not room or d["area"] == room)]
        rest = words - (_words(room) if room else set())
        # 1. names that contain every remaining word
        named = [d for d in pool if rest and rest <= _words(d["name"]) | _words(d["area"])]
        if named:
            exact = [d for d in named if _words(d["name"]) - _words(d["area"]) <= rest | _words(d["area"])]
            return (exact or named), "name"
        # 2. a type of device in a room, or everywhere: "the living room lights", "all the lights".
        # Words that aren't a room, a name or a device type ("bedroom" when there's no Bedroom)
        # mean we don't know where: never fall back to the whole house.
        type_words = {w.rstrip("s") if len(w) > 3 else w for ws in DOMAIN_WORDS.values() for w in ws}
        unexplained = rest - type_words
        if domains and (room or not unexplained):
            typed = [d for d in pool if d["domain"] in domains]
            if typed:
                return typed, "room" if room else "type"
        # 3. a looser match on any word of the name
        loose = [d for d in pool if rest & (_words(d["name"]) - DOMAIN_WORDS.get(d["domain"], set()))]
        return loose, "loose"


def closest_entities(eid: str, known) -> list[tuple[str, float]]:
    """Real entity ids that look like the one given, best first, with how alike they are (0-1)."""
    import difflib

    domain = eid.split(".")[0]
    pool = [e for e in known if e.startswith(domain + ".")] or list(known)
    squash = lambda x: x.replace("_", "").replace(".", "")
    scored = [(e, max(difflib.SequenceMatcher(None, eid, e).ratio(),
                      difflib.SequenceMatcher(None, squash(eid), squash(e)).ratio())) for e in pool]
    return sorted([x for x in scored if x[1] >= 0.75], key=lambda x: -x[1])[:5]


ACTIONS = ["on", "off", "toggle", "brightness", "temperature", "mode", "open", "close", "stop", "lock", "unlock",
           "activate", "volume", "play", "pause", "next"]


def _risky(args: dict) -> bool:
    """Needs the user's OK: unlocking, or opening something that lets people in."""
    action = args.get("action")
    target = str(args.get("target", "")).lower()
    if action == "unlock" or (action == "open" and any(w in target for w in RISKY_COVERS)):
        return True
    # A script or scene for a door or lock (a 'toggle' script) can unlock it, so it needs the
    # same OK as unlocking: otherwise naming a script 'Front door' would skip the approval.
    return action in ("activate", "on", "toggle") and any(
        w in target for w in ("lock", "door", "garage", "gate", "deadbolt"))


_EXPECT = {"on": {"on"}, "off": {"off"}, "lock": {"locked", "locking"}, "unlock": {"unlocked", "unlocking", "open"},
           "open": {"open", "opening"}, "close": {"closed", "closing"}}


def _and_names(devs: list[dict]) -> str:
    names = [d["name"] for d in devs]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _related_locks(found: list[dict], target: str, devices: list[dict]) -> list[dict]:
    """For a script or scene that works a door ('Front door' toggle script), the locks it should move."""
    if not any(d["domain"] in ("script", "scene") for d in found):
        return []
    said = _words(target) | {w for d in found for w in _words(d["name"])}
    if not said & {"lock", "door", "deadbolt", "gate", "garage"}:
        return []  # 'movie night' isn't about a lock
    words = _words(target) - _FILLER - {"lock", "door", "script", "toggle"}
    locks = [d for d in devices if d["domain"] == "lock"]
    named = [d for d in locks if words and words & _words(d["name"])]
    return named or (locks if len(locks) == 1 else [])


async def _snapshot(ha, ids: list[str]) -> dict[str, dict]:
    try:
        states = await ha.states(fresh=True)
    except HttpError:
        return {}
    return {s["entity_id"]: s for s in states if s["entity_id"] in ids}


VERIFY_SECONDS = 10.0  # how long to wait for a device to show the change


async def _verify(ha, sent: list[dict], action: str, watch: list[dict], before: dict,
                  wait: float | None = None) -> tuple[list[str], list[str]]:
    """Poll Home Assistant until each device shows the change (or time runs out)."""
    wait = VERIFY_SECONDS if wait is None else wait
    pending = {d["id"]: d for d in sent}
    locks = {w["id"]: w for w in watch}
    confirmed: list[str] = []
    deadline = asyncio.get_running_loop().time() + wait
    while True:
        now = await _snapshot(ha, list(pending) + list(locks))
        for eid, d in list(pending.items()):
            st, old = now.get(eid, {}), before.get(eid, {})
            if d["domain"] in ("script", "scene"):
                # a script records when it last ran; a scene's state IS the time it was last activated
                ran = (st.get("attributes", {}).get("last_triggered"), st.get("state"), st.get("last_changed"))
                was = (old.get("attributes", {}).get("last_triggered"), old.get("state"), old.get("last_changed"))
                ran = ran if any(ran) else None
                ok = ran and ran != was
                if locks:  # a door script: what counts is whether the lock actually moved
                    moved = [w for lid, w in locks.items()
                             if now.get(lid, {}).get("state") != before.get(lid, {}).get("state")]
                    if moved:
                        confirmed += [f"{w['name']} is now {now[w['id']]['state']}" for w in moved]
                        pending.pop(eid)
                    continue
                if ok:
                    confirmed.append(f"{d['name']} ran (Home Assistant shows it triggered)")
                    pending.pop(eid)
            elif action in _EXPECT:
                if st.get("state") in _EXPECT[action]:
                    confirmed.append(f"{d['name']} is now {st['state']}")
                    pending.pop(eid)
            elif st and st != old:  # brightness, temperature...: any change counts
                confirmed.append(f"{d['name']} updated")
                pending.pop(eid)
        if not pending or asyncio.get_running_loop().time() >= deadline:
            break
        await asyncio.sleep(1)
    unconfirmed = []
    for eid, d in pending.items():
        lock_states = ", ".join(f"{w['name']} still shows {now.get(w['id'], {}).get('state', 'unknown')}"
                                for w in locks.values())
        unconfirmed.append(f"{d['name']}: no change seen after {int(wait)} s" +
                           (f" ({lock_states})" if lock_states else
                            f" (shows {now.get(eid, {}).get('state', 'unknown')})"))
    return confirmed, unconfirmed


def register_home_tools(registry, ha: HomeAssistant) -> None:
    async def service(domain: str, svc: str, data: dict) -> list:
        return await ha._call("POST", f"/api/services/{domain}/{svc}", data) or []

    def plan(d: dict, action: str, value) -> tuple[str, str, dict] | str:
        """(domain, service, data) for one device, or why it can't."""
        dom, eid = d["domain"], d["id"]
        base = {"entity_id": eid}
        if dom in ("scene", "script") and action in ("on", "toggle", "activate", "lock", "unlock", "open", "close"):
            # A script the user uses for something ('Front door' = the lock's toggle script):
            # whatever they asked for, running it is how it's done.
            return dom, "turn_on", base
        if action in ("on", "off", "toggle"):
            if dom == "cover":
                return dom, {"on": "open_cover", "off": "close_cover", "toggle": "toggle"}[action], base
            if dom == "lock":
                return dom, {"on": "lock", "off": "unlock", "toggle": "lock"}[action], base
            if dom == "vacuum":
                return dom, {"on": "start", "off": "return_to_base", "toggle": "start"}[action], base
            return dom, f"turn_{action}" if action != "toggle" else "toggle", base
        if action == "brightness" and dom == "light":
            return dom, "turn_on", {**base, "brightness_pct": max(1, min(100, int(float(value or 100))))}
        if action == "temperature" and dom == "climate":
            return dom, "set_temperature", {**base, "temperature": float(value)}
        if action == "mode" and dom == "climate":
            return dom, "set_hvac_mode", {**base, "hvac_mode": str(value).lower()}
        if action in ("open", "close", "stop") and dom == "cover":
            return dom, f"{action}_cover", base
        if action in ("lock", "unlock") and dom == "lock":
            return dom, action, base
        if action == "activate" and dom in ("scene", "script"):
            return dom, "turn_on", base
        if dom == "media_player" and action in ("volume", "play", "pause", "next"):
            if action == "volume":
                return dom, "volume_set", {**base, "volume_level": max(0, min(100, float(value or 30))) / 100}
            return dom, {"play": "media_play", "pause": "media_pause", "next": "media_next_track"}[action], base
        return f"{d['name']} can't do '{action}'"

    @registry.register(
        "control_home",
        "Control devices through Home Assistant. 'target' is what the user called it: a device "
        "('the hall lamp'), a type in a room ('living room lights'), or an entity id from your context. "
        "'action': on, off, toggle, brightness (value 0-100), temperature (value in degrees), mode (value: "
        "heat, cool, auto, off), open, close, stop, lock, unlock, activate (scene or script), volume (value "
        "0-100), play, pause, next. Unlocking and opening garage doors or gates need the user's OK.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "action": {"type": "string", "enum": ACTIONS},
                "value": {"type": "string", "description": "For brightness, temperature, mode, volume."},
            },
            "required": ["target", "action"],
        },
        needs_approval=_risky,
    )
    async def control_home(ctx: ToolContext, target: str, action: str, value: str = "") -> str:
        if not ha.enabled:
            return "Home Assistant isn't set up yet (HA_URL and HA_TOKEN in .env)."
        hint = {"brightness": "light", "temperature": "climate", "mode": "climate", "lock": "lock",
                "unlock": "lock", "activate": "scene", "volume": "media_player"}.get(action)
        try:
            found, how = await ha.resolve(target, hint)
        except HttpError as exc:
            return f"Couldn't reach Home Assistant: {exc}"
        if not found:
            return f"No device matches '{target}'. Check the Home list in your context for the right name."
        if how == "loose" and len(found) > 1:
            return "That could be: " + "; ".join(f"{d['name']} ({d['area'] or 'no room'})" for d in found[:8]) + \
                ". Ask the user which."
        if len(found) > 1 and how in ("name", "exact") and action in ("unlock", "open", "lock"):
            return "Several devices match: " + "; ".join(d["name"] for d in found) + ". Ask which one."
        # Opening something that lets people in must have been asked for in words that say so.
        for d in found:
            if action in ("open", "on", "toggle") and d["domain"] == "cover" and d["class"] in \
                    ("garage", "gate", "door") and not _risky({"action": "open", "target": target}):
                return (f"{d['name']} is a {d['class']}; opening it needs the user's OK. Call again with action "
                        f"'open' and a target that names it, e.g. 'the {d['class']}'.")
            if action in ("off", "toggle") and d["domain"] == "lock":
                return "Unlocking needs the user's OK: call again with action 'unlock'."
        sent, problems = [], []
        devices_now = await ha.devices()
        watch = _related_locks(found, target, devices_now)  # a door script: watch the lock it should move
        if watch and action in ("lock", "unlock"):
            # A toggle script flips the lock whichever way it is: running it to "lock" an already
            # locked door would unlock it. Check first.
            want = "locked" if action == "lock" else "unlocked"
            states = await _snapshot(ha, [w["id"] for w in watch])
            if states and all(st.get("state") == want for st in states.values()):
                return f"Nothing to do: {_and_names(watch)} {'is' if len(watch) == 1 else 'are'} already {want}."
        before = await _snapshot(ha, [d["id"] for d in found] + [w["id"] for w in watch])
        for d in found:
            step = plan(d, action, value)
            if isinstance(step, str):
                problems.append(step)
                continue
            try:
                await service(*step)
                sent.append(d)
            except (HttpError, ValueError) as exc:
                problems.append(f"{d['name']}: {exc}")
        if not sent:
            return "Nothing changed. " + " ".join(problems)
        # Home Assistant accepting a command isn't the device doing it: read it back.
        confirmed, unconfirmed = await _verify(ha, sent, action, watch, before)
        parts = []
        if confirmed:
            parts.append("Done and confirmed: " + "; ".join(confirmed) + ".")
        if unconfirmed:
            parts.append("Sent, but NOT confirmed: " + "; ".join(unconfirmed) +
                         ". Tell the user it may not have worked; don't say it's done.")
        if problems:
            parts.append("Couldn't: " + " ".join(problems))
        return " ".join(parts)

    @registry.register(
        "name_device",
        "Save what the user calls a Home Assistant device, so it's never forgotten: 'the back door is "
        "binary_sensor.back_door_sensor_intrusion'. Spoken entity ids come out as words ('binary sensor dot "
        "back door sensor intrusion'): turn them into the real id, and check it against home_status if unsure. "
        "Leave 'name' empty to remove a saved name.",
        {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string", "description": "e.g. binary_sensor.back_door_sensor_intrusion"},
                "name": {"type": "string", "description": "What the user calls it, e.g. 'Back door'"},
            },
            "required": ["entity_id"],
        },
    )
    async def name_device(ctx: ToolContext, entity_id: str, name: str = "") -> str:
        if not ha.enabled:
            return "Home Assistant isn't set up yet."
        eid = entity_id.strip().lower().replace(" ", "_")
        try:
            known = {s["entity_id"] for s in await ha.states(fresh=True)}
        except HttpError as exc:
            return f"Couldn't reach Home Assistant to check that id: {exc}"
        fixed = ""
        if eid not in known:
            close = closest_entities(eid, known)
            squash = lambda x: x.replace("_", "").replace(" ", "")
            same = [e for e, _ in close if squash(e) == squash(eid)]
            if len(same) == 1:  # only underscores differ (gen2 vs gen_2): it's that one
                close = [(same[0], 1.0)]
            # one clear winner: use it and say so
            if close and close[0][1] >= 0.9 and (len(close) == 1 or close[0][1] - close[1][1] >= 0.05):
                fixed = f" (Home Assistant spells it {close[0][0]}, not {eid})"
                eid = close[0][0]
            else:
                hint = ", ".join(e for e, _ in close[:5])
                return (f"There's no entity '{eid}' in Home Assistant." +
                        (f" The closest are: {hint}. Ask the user which." if hint else ""))
        ha.set_name(eid, name or None)
        if not name:
            return f"Removed your name for {eid}."
        return f"Saved: '{name}' is {eid}{fixed}. It's in your context from now on, with its live state."

    @registry.register(
        "home_status",
        "Look up devices and sensors in Home Assistant that aren't in your context, or get details "
        "(brightness, temperatures, battery, when it last changed). 'query' is what to look for: "
        "'garage', 'upstairs temperature', 'locks'.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    )
    async def home_status(ctx: ToolContext, query: str) -> str:
        if not ha.enabled:
            return "Home Assistant isn't set up yet (HA_URL and HA_TOKEN in .env)."
        try:
            found, _ = await ha.resolve(query)
            if not found:  # search everything, not just the shown kinds
                words = _words(query) - _FILLER
                found = [{"id": s["entity_id"], "domain": s["entity_id"].split(".")[0],
                          "name": s.get("attributes", {}).get("friendly_name", s["entity_id"]), "area": "",
                          "state": s.get("state"), "class": s.get("attributes", {}).get("device_class"),
                          "attrs": s.get("attributes", {})}
                         for s in await ha.states() if words & _words(s.get("attributes", {}).get("friendly_name", ""))]
        except HttpError as exc:
            return f"Couldn't reach Home Assistant: {exc}"
        if not found:
            return f"Nothing in Home Assistant matches '{query}'."
        lines = []
        for d in found[:15]:
            a = d["attrs"]
            extra = [f"{k}={a[k]}" for k in ("brightness", "current_temperature", "temperature", "hvac_action",
                                             "current_position", "battery_level", "volume_level") if k in a]
            lines.append(f"{d['name']} [{d['id']}] in {d['area'] or 'no room'}: {ha.state_text(d) or d['state']}"
                         + (f" ({', '.join(extra)})" if extra else ""))
        return "\n".join(lines)
