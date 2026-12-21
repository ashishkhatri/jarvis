"""The household Pantry app (github.com/ashishkhatri/pantry), through its API.

Set PANTRY_URL (e.g. http://192.168.1.60:8790) and PANTRY_KEY (Pantry: Settings > API keys).
Jarvis acts as whoever made the key.

- Tools: what's in stock and what's expiring; add food; use some up or throw it out; recipes
  from what's there.
- Expiring food: each item is announced once, when it first gets close to its date (Pantry's
  "use soon", 3 days by default) or is found already past it; the briefing lists them too.
- Ran out: anything that runs out and isn't back in stock goes on the Shopping list, whether it
  ran out through Jarvis or in the Pantry app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from . import lists
from .http import HttpError, request_json
from .tools import ToolContext

log = logging.getLogger(__name__)

SHOPPING = "Shopping"
CHECK_EVERY = 15 * 60          # seconds between looks at Pantry
SEEN_FINISHED = "pantry_finished_seen"
ANNOUNCED = "pantry_expiry_announced"
LOCATIONS = ("pantry", "fridge", "freezer")


class PantryError(Exception):
    pass


class Pantry:
    def __init__(self, settings, memory):
        self.url = (getattr(settings, "pantry_url", "") or "").rstrip("/")
        self.key = getattr(settings, "pantry_key", "") or ""
        self.memory = memory
        self.request = request_json      # replaced in tests

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    async def call(self, method: str, path: str, body=None):
        try:
            _, data = await self.request(method, self.url + path, {"Authorization": f"Bearer {self.key}"}, body)
        except HttpError as exc:
            raise PantryError(str(exc)) from exc
        return data or {}

    # --- reading ---------------------------------------------------------------------------
    async def items(self, q: str = "", location: str = "") -> list[dict]:
        from urllib.parse import urlencode

        params = {k: v for k, v in (("q", q), ("location", location)) if v}
        return (await self.call("GET", "/api/items" + ("?" + urlencode(params) if params else "")))["items"]

    async def expiring(self) -> list[dict]:
        s = await self.call("GET", "/api/summary")
        return s.get("expired", []) + s.get("soon", [])

    # --- changing --------------------------------------------------------------------------
    async def add(self, name: str, quantity: float = 1, location: str = "", expires_on: str = "",
                  opened: bool = False) -> dict:
        body = {"product": {"name": name}, "quantity": quantity or 1, "source": "manual", "opened": opened}
        if location:
            body["location"] = location
        if expires_on:
            body["expires_on"] = expires_on
        return await self.call("POST", "/api/items", body)

    async def use(self, item: dict, quantity, reason: str = "used") -> dict:
        return await self.call("POST", f"/api/items/{item['id']}/use", {"quantity": quantity, "reason": reason})

    async def recipes(self, can_make: bool, q: str = "") -> list[dict]:
        from urllib.parse import urlencode

        params = {"limit": 6, **({"can_make": "1"} if can_make else {}), **({"q": q} if q else {})}
        return (await self.call("GET", "/api/recipes?" + urlencode(params)))["recipes"]

    async def finished(self) -> list[dict]:
        return (await self.call("GET", "/api/finished"))["items"]

    # --- what's new, for the scheduler -----------------------------------------------------
    def _load(self, key: str) -> list | None:
        raw = self.memory.get(key)
        return json.loads(raw) if raw else None

    def _save(self, key: str, value) -> None:
        self.memory.put(key, json.dumps(value))

    async def ran_out(self) -> list[str]:
        """Products that ran out since last time (and aren't back), put on the Shopping list.
        The first time, everything already out counts as seen: no dumping the whole history."""
        out = await self.finished()
        marks = [f"{p['product_id']}@{p['finished_on']}" for p in out]
        seen = self._load(SEEN_FINISHED)
        self._save(SEEN_FINISHED, sorted(set(marks) | set(seen or []))[-500:])
        if seen is None:
            return []
        fresh = [p["name"] for p, m in zip(out, marks) if m not in set(seen)]
        return to_shopping_list(self.memory, fresh)

    async def newly_expiring(self) -> list[dict]:
        """Items getting close to their date (or past it) that haven't been mentioned yet."""
        items = await self.expiring()
        said = set(self._load(ANNOUNCED) or [])
        fresh = [i for i in items if i["id"] not in said]
        live = {i["id"] for i in items}
        self._save(ANNOUNCED, sorted((said & live) | {i["id"] for i in fresh}))   # forget ones that are gone
        return fresh


def to_shopping_list(memory, names: list[str]) -> list[str]:
    if not names:
        return []
    lst = lists.find_list(memory, SHOPPING)
    list_id = lst["id"] if lst else lists.create_list(memory, SHOPPING)
    return lists.add_items(memory, list_id, names)


def when(days_left) -> str:
    if days_left is None:
        return ""
    if days_left < -1:
        return f"went off {-days_left} days ago"
    if days_left == -1:
        return "went off yesterday"
    if days_left == 0:
        return "expires today"
    if days_left == 1:
        return "expires tomorrow"
    return f"expires in {days_left} days"


def item_line(i: dict) -> str:
    qty = i.get("quantity")
    amount = "" if qty in (None, 1, 1.0) else f"{qty:g} × "
    bits = [f"{amount}{i['name']}" + (f" ({i['brand']})" if i.get("brand") else ""), i.get("location", "")]
    w = when(i.get("days_left"))
    return ", ".join(b for b in bits if b) + (f": {w}" if w else "") + (" (opened)" if i.get("opened") else "")


def expiring_sentence(items: list[dict]) -> str:
    parts = [f"the {i['name']} {when(i.get('days_left'))}" for i in items[:6]]
    if len(items) > 6:
        parts.append(f"{len(items) - 6} more")
    return (", ".join(parts[:-1]) + " and " + parts[-1]) if len(parts) > 1 else parts[0]


def _pick(items: list[dict], name: str) -> tuple[list[dict], str]:
    """The stock that ``name`` means: one product's items, first-expiring first; or a question."""
    if not items:
        return [], f"There's no {name} in the pantry."
    low = name.lower().strip()
    products: dict[int, list[dict]] = {}
    for i in items:
        products.setdefault(i["product_id"], []).append(i)
    if len(products) > 1:
        exact = {pid: its for pid, its in products.items() if its[0]["name"].lower() == low}
        if len(exact) == 1:
            products = exact
        else:
            names = sorted({its[0]["name"] for its in products.values()})
            return [], f"Which one: {', '.join(names)}? Ask the user; don't guess."
    stock = next(iter(products.values()))
    stock.sort(key=lambda i: (i.get("expires_on") is None, i.get("expires_on") or "", i["id"]))
    return stock, ""


def register_pantry_tools(registry, pantry: Pantry) -> None:
    if not pantry.enabled:
        return

    def failed(exc) -> str:
        return f"Couldn't reach the Pantry app ({exc}). Say so; don't guess."

    @registry.register(
        "pantry",
        "What food is in the house (Pantry app): search for something ('do we have eggs?'), list a "
        "place (pantry, fridge, freezer), or what's expiring ('what should we use up?'). Each item has "
        "its quantity, place and how long until it goes off.",
        {"type": "object", "properties": {
            "search": {"type": "string", "description": "a food, e.g. 'milk'; leave out to list"},
            "location": {"type": "string", "enum": list(LOCATIONS)},
            "expiring": {"type": "boolean", "description": "only what's past its date or close to it"},
        }, "required": []},
    )
    async def pantry_tool(ctx: ToolContext, search: str = "", location: str = "", expiring: bool = False) -> str:
        try:
            items = await pantry.expiring() if expiring else await pantry.items(search, location)
        except PantryError as exc:
            return failed(exc)
        if expiring:
            items = [i for i in items if (not search or search.lower() in i["name"].lower())
                     and (not location or i.get("location") == location)]
        if not items:
            what = f"no {search}" if search else "nothing expiring soon" if expiring else "nothing"
            return f"Pantry app: {what}" + (f" in the {location}" if location else "") + "."
        lines = [item_line(i) for i in items[:30]]
        more = f"\n(and {len(items) - 30} more)" if len(items) > 30 else ""
        return f"Pantry app, {len(items)} item(s):\n" + "\n".join(f"- {l}" for l in lines) + more

    @registry.register(
        "pantry_add",
        "Put food into the Pantry app: bought or brought home ('add two cartons of milk to the fridge'). "
        "Leave out what wasn't said: Pantry picks the place and expiry date itself.",
        {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"},
                "quantity": {"type": "number"},
                "location": {"type": "string", "enum": list(LOCATIONS)},
                "expires_on": {"type": "string", "description": "YYYY-MM-DD, only if said"},
                "opened": {"type": "boolean"},
            }, "required": ["name"]}},
        }, "required": ["items"]},
    )
    async def pantry_add(ctx: ToolContext, items: list) -> str:
        done = []
        for it in items:
            try:
                r = await pantry.add(str(it.get("name", "")).strip(), it.get("quantity") or 1, it.get("location") or "",
                                     it.get("expires_on") or "", bool(it.get("opened")))
            except PantryError as exc:
                return (f"Added {', '.join(done)}; then: " if done else "") + failed(exc)
            done.append(item_line(r.get("item") or {"name": it.get("name")}))
        return "Added to the Pantry app: " + "; ".join(done) + "."

    @registry.register(
        "pantry_use",
        "Take food out of the Pantry app: used ('we finished the milk', 'I used 2 eggs') or thrown out "
        "('the spinach went bad'). Whatever runs out goes on the Shopping list.",
        {"type": "object", "properties": {
            "name": {"type": "string"},
            "quantity": {"type": "number", "description": "how many; leave out for all of it"},
            "thrown_out": {"type": "boolean"},
        }, "required": ["name"]},
    )
    async def pantry_use(ctx: ToolContext, name: str, quantity: float | None = None, thrown_out: bool = False) -> str:
        try:
            stock, ask = _pick(await pantry.items(name), name)
        except PantryError as exc:
            return failed(exc)
        if ask:
            return ask
        left = sum(i["quantity"] for i in stock) if quantity is None else float(quantity)
        reason = "discarded" if thrown_out else "used"
        taken = 0.0
        try:
            for i in stock:
                if left <= 0:
                    break
                take = min(left, i["quantity"])
                await pantry.use(i, take, reason)
                taken += take
                left -= take
        except PantryError as exc:
            return failed(exc)
        remaining = sum(i["quantity"] for i in stock) - taken
        product = stock[0]["name"]
        out = f"Pantry app: {'threw out' if thrown_out else 'used'} {taken:g} {product}"
        if remaining > 0:
            return out + f"; {remaining:g} left."
        added = to_shopping_list(pantry.memory, [product])
        return out + "; none left" + (", so it's on the Shopping list." if added else " (already on the Shopping list).")

    @registry.register(
        "recipe_ideas",
        "Recipes from the Pantry app that use what's in the house, fewest missing ingredients first, "
        "favouring food that's about to go off. 'can_make' = only ones with nothing missing.",
        {"type": "object", "properties": {
            "can_make": {"type": "boolean"},
            "search": {"type": "string", "description": "e.g. 'chicken', 'soup'"},
        }, "required": []},
    )
    async def recipe_ideas(ctx: ToolContext, can_make: bool = False, search: str = "") -> str:
        try:
            found = await pantry.recipes(can_make, search)
        except PantryError as exc:
            return failed(exc)
        if not found:
            return "The Pantry app has no recipes that fit" + (f" '{search}'" if search else "") + "."
        lines = []
        for r in found:
            miss = [m["name"] for m in r.get("missing", [])]
            bits = ["nothing missing" if not miss else "missing " + ", ".join(miss[:5])]
            if r.get("uses_soon"):
                bits.append("uses up " + ", ".join(r["uses_soon"]))
            lines.append(f"- {r['title']}: " + "; ".join(bits))
        return "Recipes from the Pantry app:\n" + "\n".join(lines)


class PantryWatch:
    """From the scheduler: every CHECK_EVERY, put what ran out on the Shopping list and say what's
    newly expiring (not in quiet hours: it waits until they're over)."""

    def __init__(self, pantry: Pantry, say, quiet, user_name: str):
        self.pantry, self.say, self.quiet, self.user_name = pantry, say, quiet, user_name
        self._next = 0.0
        self._task: asyncio.Task | None = None

    def tick(self) -> None:
        if not self.pantry.enabled or (self._task and not self._task.done()) or time.monotonic() < self._next:
            return
        if self.quiet():          # nothing is lost by waiting: it's all still there in the morning
            return
        self._next = time.monotonic() + CHECK_EVERY
        self._task = asyncio.ensure_future(self.check())

    async def check(self) -> None:
        try:
            added = await self.pantry.ran_out()
            if added:
                log.info("Pantry: ran out of %s; on the Shopping list", ", ".join(added))
            fresh = await self.pantry.newly_expiring()
        except PantryError as exc:
            log.info("Pantry check failed: %s", exc)
            return
        except Exception:
            log.exception("Pantry check failed")
            return
        if fresh:
            await self.say(f"Pardon me, {self.user_name}. From the pantry: {expiring_sentence(fresh)}.")


async def briefing_lines(pantry: Pantry) -> list[str]:
    if not pantry.enabled:
        return []
    items = await pantry.expiring()
    return [f"- Food to use up: {item_line(i)}" for i in items[:8]]
