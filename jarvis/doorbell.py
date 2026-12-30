"""The doorbell: who's at the door, said in the rooms, with the picture on the phone.

Brand-agnostic. The ring and motion come from any Home Assistant entities (a binary sensor that
turns on, an event entity, anything whose state changes), and the picture from any Home Assistant
camera or any camera snapshot URL. The model looks at the snapshot and says who's there.

    DOORBELL_CAMERA=camera.front_door            (or http://user:pass@192.168.1.40/cgi-bin/snapshot.cgi)
    DOORBELL_RING=binary_sensor.front_door_button
    DOORBELL_MOTION=binary_sensor.front_door_person   (optional; spoken only when a person is seen)

A ring is always said. Motion is said only when the model sees a person, not again within
DOORBELL_COOLDOWN seconds (or right after a ring), and during quiet hours only goes to the phone.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time
import urllib.parse
import urllib.request

from .http import HttpError, request_json
from .tools import ToolContext

log = logging.getLogger(__name__)

NOBODY = "NOBODY"
RING_REPEAT = 30   # seconds: a doorbell that reports one press twice (or a second press) is one visitor
PROMPT = (
    "This is a snapshot from the front-door camera. In one short spoken sentence, say who is at the "
    "door, as a butler would to the homeowner: how many people, what they look like and anything "
    "telling (a uniform, a package, a delivery bag, children, a dog). Describe what you see; don't "
    "guess names. No preamble. If there's no person in the picture, answer exactly " + NOBODY + "."
)
ON_STATES = {"on", "detected", "ringing", "pressed", "motion", "occupied", "home", "open", "true"}


def _entities(value: str) -> list[str]:
    return [e.strip() for e in (value or "").split(",") if e.strip()]


def _fetch(url: str, headers: dict, timeout: float) -> bytes:
    """A snapshot URL, with the user:password in it used for basic or digest login (IP cameras
    such as Amcrest and Dahua want digest)."""
    parts = urllib.parse.urlsplit(url)
    handlers = []
    if parts.username:
        password = urllib.parse.unquote(parts.password or "")
        user = urllib.parse.unquote(parts.username)
        netloc = parts.hostname + (f":{parts.port}" if parts.port else "")
        url = urllib.parse.urlunsplit(parts._replace(netloc=netloc))
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, url, user, password)
        handlers = [urllib.request.HTTPDigestAuthHandler(mgr), urllib.request.HTTPBasicAuthHandler(mgr)]
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-assistant", **headers})
    try:
        with opener.open(req, timeout=timeout) as r:   # noqa: S310 - the user's own camera / HA
            return r.read()
    except Exception as exc:
        raise HttpError(f"couldn't get the picture: {getattr(exc, 'reason', exc)}") from exc


class Doorbell:
    def __init__(self, settings, ha, brain=None):
        self.settings = settings
        self.ha = ha
        self.brain = brain                  # for the model client and its no-thinking switch
        self.camera = (getattr(settings, "doorbell_camera", "") or "").strip()
        self.ring = _entities(getattr(settings, "doorbell_ring", ""))
        self.motion = _entities(getattr(settings, "doorbell_motion", ""))
        self.user = getattr(settings, "user_name", "") or "sir"
        self.cooldown = float(getattr(settings, "doorbell_cooldown", 120) or 120)
        self.say = None                     # async text -> None: the rooms
        self.push_image = None              # async (text, jpeg) -> None: the phone
        self.quiet = lambda: False
        self.fetch = _fetch                 # replaced in tests
        self._seen: dict[str, tuple] = {}   # entity -> (state, last_changed)
        self._last_ring = float("-inf")     # monotonic time can be small right after boot
        self._last_motion = float("-inf")
        self._task: asyncio.Task | None = None

    @property
    def enabled(self) -> bool:
        uses_ha = not self.camera.startswith(("http://", "https://")) or self.ring or self.motion
        return bool(self.camera) and (not uses_ha or self.ha.enabled)

    # --- the picture ----------------------------------------------------------------------
    async def snapshot(self) -> bytes:
        if self.camera.startswith(("http://", "https://")):
            jpeg = await asyncio.to_thread(self.fetch, self.camera, {}, 10)
        else:
            # Home Assistant resizes on the way out: plenty for describing a visitor, and quick for the model.
            url = f"{self.settings.ha_url.rstrip('/')}/api/camera_proxy/{self.camera}?width=1024"
            jpeg = await asyncio.to_thread(self.fetch, url, {"Authorization": f"Bearer {self.settings.ha_token}"}, 10)
        self._keep(jpeg)
        return jpeg

    def _keep(self, jpeg: bytes) -> None:
        """The last picture looked at, so a wrong answer can be checked against what Jarvis saw."""
        try:
            path = self.settings.data_dir / "doorbell-last.jpg"
            path.write_bytes(jpeg)
        except OSError:
            pass

    async def describe(self, jpeg: bytes) -> str | None:
        """One sentence about who's there, or None if the model sees nobody."""
        brain = self.brain
        model = getattr(self.settings, "doorbell_vision_model", "") or self.settings.llm_model
        extra = {**self.settings.llm_extra_body, **(brain.profile.get("think_off", {}) if brain else {})}
        image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        resp = await brain.client.chat.completions.create(
            model=model, temperature=0.2, max_tokens=120,
            messages=[{"role": "user", "content": [{"type": "text", "text": PROMPT},
                                                   {"type": "image_url", "image_url": {"url": image}}]}],
            **({"extra_body": extra} if extra else {}))
        text = (resp.choices[0].message.content or "").strip().strip('"')
        log.info("doorbell: the model saw: %s", text or "(nothing)")
        if not text or text.upper().strip(" .!") == NOBODY or text.upper().startswith(NOBODY + "."):
            return None
        return text

    # --- watching -------------------------------------------------------------------------
    def start(self) -> None:
        if self.enabled and (self.ring or self.motion) and self._task is None:
            self._task = asyncio.ensure_future(self.run())
            log.info("doorbell: watching %s", ", ".join(self.ring + self.motion))

    async def verify(self) -> list[str]:
        """Warn about settings that can't work (a typo'd or removed entity), instead of silently never firing."""
        problems = []
        headers = {"Authorization": f"Bearer {self.settings.ha_token}"}
        names = [("DOORBELL_RING", e) for e in self.ring] + [("DOORBELL_MOTION", e) for e in self.motion]
        if not self.camera.startswith(("http://", "https://")):
            names.append(("DOORBELL_CAMERA", self.camera))
        for setting, entity in names:
            try:
                status, state = await request_json("GET", f"{self.settings.ha_url.rstrip('/')}/api/states/{entity}",
                                                   headers, timeout=5)
            except HttpError as exc:
                state, status = None, str(exc)
            if not state or str(state.get("state")) == "unavailable":
                why = "is unavailable (disabled, or its integration was removed?)" if state else \
                    "doesn't exist in Home Assistant (check the spelling, e.g. binary_sensor. with an underscore)"
                problems.append(f"{setting}={entity} {why}")
        for p in problems:
            log.warning("doorbell: %s", p)
        return problems

    async def run(self) -> None:
        try:
            await self.verify()
        except Exception:
            log.exception("doorbell: couldn't check the settings")
        while True:
            try:
                await self.check()
            except Exception:   # never let the doorbell take Jarvis down
                log.exception("doorbell check failed")
            await asyncio.sleep(1)

    def _triggered(self, entity: str, state: dict) -> bool:
        """Did this entity fire since the last look? A binary sensor that turned on, an event
        entity's new timestamp, or a change that came and went between looks."""
        now = (state.get("state"), state.get("last_changed"))
        value = str(now[0]).lower()
        if value in ("unavailable", "unknown"):
            # Home Assistant restarting, or the device dropping off: start over once it's back, so
            # coming back ("off" again, with a new last_changed) isn't taken for a press.
            self._seen.pop(entity, None)
            return False
        before = self._seen.get(entity)
        self._seen[entity] = now
        if before is None or now == before:
            return False
        if entity.startswith("event.") or value[:4].isdigit():   # event entities: the state is when it fired
            return now[0] != before[0]        # restored after a restart: same time, new last_changed
        if value in ON_STATES:
            return True
        return before[0] == now[0]   # off -> on -> off between looks: same state, new last_changed

    async def check(self) -> list[str]:
        fired = []
        for entity in self.ring + self.motion:
            try:
                state = (await request_json("GET", f"{self.settings.ha_url.rstrip('/')}/api/states/{entity}",
                                            {"Authorization": f"Bearer {self.settings.ha_token}"}, timeout=5))[1]
            except HttpError as exc:
                log.debug("doorbell: %s: %s", entity, exc)
                self._seen.pop(entity, None)   # Home Assistant unreachable (restarting): start over
                continue
            if state and self._triggered(entity, state):
                fired.append("ring" if entity in self.ring else "motion")
        said = []
        if "ring" in fired:
            said.append(await self.visitor("ring"))
        elif "motion" in fired:
            said.append(await self.visitor("motion"))
        return [s for s in said if s]

    async def visitor(self, why: str) -> str | None:
        now = time.monotonic()
        if why == "motion" and (now - self._last_motion < self.cooldown or now - self._last_ring < self.cooldown):
            return None
        if why == "ring":
            if now - self._last_ring < RING_REPEAT:
                log.info("doorbell: ring again within %ds; already announced", RING_REPEAT)
                return None
            self._last_ring = now
        jpeg = b""
        who = None
        failed = False
        try:
            jpeg = await self.snapshot()
            who = await self.describe(jpeg)
        except Exception as exc:
            log.warning("doorbell: couldn't see who it is: %s", exc)
            failed = True
            if why == "motion":
                return None
        if why == "motion":
            if who is None:
                return None
            self._last_motion = now
            text = f"Someone's at the door, {self.user}: {who}"
        else:
            text = f"The doorbell, {self.user}: {who}" if who else \
                f"Someone's at the door, {self.user}. I couldn't get a look at the camera." if failed else \
                f"Someone rang the doorbell, {self.user}, but I can't see anyone."
        log.info("doorbell (%s): %s", why, text)
        if self.say and not (why == "motion" and self.quiet()):
            await self.say(text)
        if self.push_image and jpeg:
            await self.push_image(text, jpeg)
        return text


def register_doorbell_tools(registry, doorbell: Doorbell) -> None:
    if not doorbell.enabled:
        return

    @registry.register(
        "look_at_door",
        "Look at the front-door camera now and say who or what is there (\"who's at the door?\", "
        "\"is anyone outside?\", \"did my package come?\").",
        {"type": "object", "properties": {}, "required": []},
    )
    async def look_at_door(ctx: ToolContext) -> str:
        try:
            jpeg = await doorbell.snapshot()
            who = await doorbell.describe(jpeg)
        except Exception as exc:
            log.warning("doorbell: look_at_door couldn't see the camera (%s): %s", doorbell.camera, exc)
            return f"I couldn't see the door camera: {exc}"
        if doorbell.push_image:
            await doorbell.push_image(who or "Nobody at the door.", jpeg)
        return f"At the door: {who}" if who else "There's nobody at the door."
