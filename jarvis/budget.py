"""The household Budget app (github.com/ashishkhatri/budget), through its API.

Set BUDGET_URL (e.g. http://192.168.1.61:8765) and BUDGET_KEY (Budget: Settings > Sign-in & API
keys). Budget syncs with the banks itself (every 6 hours); Jarvis only reads and makes small changes.

- Only voices Jarvis knows may use it: for a voice he doesn't recognise, every budget tool
  says no. Typed requests (the app, the CLI) count as the owner's, as everywhere.
- Tools: spending questions; upcoming bills; recent unusual charges; recategorizing a
  transaction; adding a cash purchase.
- Unusual charges: after each check (every 30 minutes) new transactions are compared with the
  merchant's history, and flagged ones are sent to the phone as a notification. They're never
  said aloud in a room, where anyone could hear.
  Flagged: an expense of $50 or more at a merchant never charged before; or a charge at least
  twice the merchant's usual (median) amount and at least $25 more.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import people
from .http import HttpError, request_json
from .tools import ToolContext

log = logging.getLogger(__name__)

CHECK_EVERY = 30 * 60
LAST_SEEN = "budget_last_tx_id"
FLAGS = "budget_flags"
NEW_MERCHANT_CENTS = 5000
BIGGER_TIMES = 2.0
BIGGER_BY_CENTS = 2500
NOT_YOU = ("Only people whose voices I know can ask about the budget. Say you can't help with "
           "that, without giving any figures.")


class BudgetError(Exception):
    pass


def money(cents: int) -> str:
    v = abs(cents) / 100
    return f"${v:,.0f}" if v >= 1000 else f"${v:,.2f}"


class Budget:
    def __init__(self, settings, memory):
        self.url = (getattr(settings, "budget_url", "") or "").rstrip("/")
        self.key = getattr(settings, "budget_key", "") or ""
        self.memory = memory
        self.tz = ZoneInfo(getattr(settings, "timezone", "") or "UTC")
        self.request = request_json      # replaced in tests

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def today(self) -> date:
        return datetime.now(self.tz).date()

    async def call(self, method: str, path: str, body=None, **params):
        query = {k: v for k, v in params.items() if v not in (None, "")}
        url = self.url + path + ("?" + urlencode(query) if query else "")
        try:
            _, data = await self.request(method, url, {"Authorization": f"Bearer {self.key}"}, body, timeout=20)
        except HttpError as exc:
            raise BudgetError(str(exc)) from exc
        return data if data is not None else {}

    async def categories(self) -> list[dict]:
        return (await self.call("GET", "/api/meta"))["categories"]

    async def category(self, name: str) -> tuple[dict | None, list[dict]]:
        cats = await self.categories()
        low = name.lower().strip()
        exact = [c for c in cats if c["name"].lower() == low]
        part = [c for c in cats if low and (low in c["name"].lower() or c["name"].lower() in low)]
        hit = exact or part
        return (hit[0] if len(hit) == 1 else None), cats

    async def transactions(self, **params) -> dict:
        return await self.call("GET", "/api/transactions", **params)

    # --- unusual charges -------------------------------------------------------------------
    async def unusual(self) -> list[dict]:
        """New transactions since the last look that are out of the ordinary. The first time,
        everything already there counts as seen."""
        since = self.memory.get(LAST_SEEN)
        recent = (await self.transactions(**{"from": (self.today() - timedelta(days=60)).isoformat(),
                                             "sort": "date", "limit": 2000}))["items"]
        if not recent:
            return []
        top = max(t["id"] for t in recent)
        self.memory.put(LAST_SEEN, str(max(top, int(since or 0))))
        if since is None:
            return []
        kinds = {c["id"]: c["kind"] for c in await self.categories()}
        flagged = []
        for t in sorted((t for t in recent if t["id"] > int(since)), key=lambda t: t["id"]):
            if t["amount_cents"] >= 0 or kinds.get(t["category_id"]) != "expense" or not t.get("merchant_id"):
                continue
            history = [h for h in (await self.transactions(merchant_id=t["merchant_id"], limit=200))["items"]
                       if h["id"] != t["id"] and h["amount_cents"] < 0]
            spent = -t["amount_cents"]
            why = ""
            if not history and spent >= NEW_MERCHANT_CENTS:
                why = "first charge from this merchant"
            elif history:
                usual = statistics.median(-h["amount_cents"] for h in history)
                if spent >= usual * BIGGER_TIMES and spent - usual >= BIGGER_BY_CENTS:
                    why = f"usually {money(round(usual))}"
            if why:
                flagged.append({"id": t["id"], "date": t["date"], "merchant": t.get("merchant") or t["description"],
                                "amount_cents": t["amount_cents"], "account": t.get("account"), "why": why})
        if flagged:
            kept = json.loads(self.memory.get(FLAGS) or "[]")
            self.memory.put(FLAGS, json.dumps((kept + flagged)[-50:]))
        return flagged


def flag_line(f: dict) -> str:
    return f"{money(f['amount_cents'])} at {f['merchant']} on {f['date']}" + \
        (f" ({f['account']})" if f.get("account") else "") + f": {f['why']}"


def _allowed() -> bool:
    p = people.current()
    return p is None or p.known


def _month_range(today: date, month: str = "") -> tuple[date, date]:
    if month:
        y, m = (int(x) for x in month.split("-")[:2])
    else:
        y, m = today.year, today.month
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    return start, min(end, today) if (y, m) == (today.year, today.month) else end


def register_budget_tools(registry, budget: Budget) -> None:
    if not budget.enabled:
        return

    def failed(exc) -> str:
        return f"Couldn't reach the Budget app ({exc}). Say so; don't guess."

    def period(month: str, start: str, end: str) -> tuple[date, date]:
        if start or end:
            s = date.fromisoformat(start) if start else date.fromisoformat(end).replace(day=1)
            e = date.fromisoformat(end) if end else budget.today()
            return (s, e) if s <= e else (e, s)
        return _month_range(budget.today(), month)

    @registry.register(
        "spending",
        "Money questions, from the Budget app (bank transactions): how much was spent, on what, where. "
        "With no search or category: income, spending and the top categories and merchants for the "
        "period. With a search (merchant or words, e.g. 'Amazon', 'H-E-B') or a category (e.g. "
        "'Groceries'): the total and the transactions. Period: a month (YYYY-MM) or start/end dates "
        "(YYYY-MM-DD); leave all out for this month so far.",
        {"type": "object", "properties": {
            "month": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"},
            "search": {"type": "string"}, "category": {"type": "string"},
        }, "required": []},
    )
    async def spending(ctx: ToolContext, month: str = "", start: str = "", end: str = "",
                       search: str = "", category: str = "") -> str:
        if not _allowed():
            return NOT_YOU
        try:
            s, e = period(month, start, end)
        except ValueError:
            return "Dates must be YYYY-MM-DD and months YYYY-MM."
        span = f"{s.isoformat()} to {e.isoformat()}"
        try:
            if search or category:
                cid = None
                if category:
                    cat, cats = await budget.category(category)
                    if not cat:
                        return f"No single category matches '{category}'. Categories: " + \
                            ", ".join(c["name"] for c in cats)
                    cid = cat["id"]
                r = await budget.transactions(**{"from": s.isoformat(), "to": e.isoformat(), "q": search,
                                                 "category_id": cid, "limit": 200})
                items = r["items"]
                if not items:
                    return f"Budget app: no transactions matching that, {span}."
                out_c = -sum(t["amount_cents"] for t in items if t["amount_cents"] < 0)
                in_c = sum(t["amount_cents"] for t in items if t["amount_cents"] > 0)
                head = (f"Budget app, {span}: {r['total']} transaction(s), {money(out_c)} spent"
                        + (f", {money(in_c)} received" if in_c else "") + ".")
                lines = [f"- {t['date']} {t.get('merchant') or t['description']}: "
                         f"{'-' if t['amount_cents'] < 0 else '+'}{money(t['amount_cents'])}" for t in items[:15]]
                return head + "\n" + "\n".join(lines) + (f"\n(and {len(items) - 15} more)" if len(items) > 15 else "")
            r = await budget.call("GET", "/api/summary", start=s.isoformat(), end=e.isoformat())
        except BudgetError as exc:
            return failed(exc)
        if r.get("empty"):
            return "The Budget app has no transactions yet."
        lines = [f"Budget app, {span}: spent {money(r['spend_cents'])}, income {money(r['income_cents'])} "
                 f"(the period before: spent {money(r['prev_spend_cents'])}).",
                 f"Bank data runs to {r.get('data_last')}."]
        cats = [c for c in r.get("by_category", []) if c.get("spent_cents")][:8]
        if cats:
            lines.append("By category: " + "; ".join(
                f"{c['name']} {money(c['spent_cents'])}" + (f" of {money(c['budget_cents'])} budget"
                                                            if c.get("budget_cents") else "") for c in cats))
        if r.get("top_merchants"):
            lines.append("Top merchants: " + "; ".join(f"{m['merchant']} {money(m['spent_cents'])}"
                                                       for m in r["top_merchants"][:5]))
        if r.get("uncategorized"):
            lines.append(f"{r['uncategorized']} transaction(s) still uncategorized.")
        return "\n".join(lines)

    @registry.register(
        "upcoming_bills",
        "Bills and subscriptions coming up, from the regular charges the Budget app has found "
        "(rent, utilities, streaming...), with amounts and due dates. 'days': how far ahead (default 14).",
        {"type": "object", "properties": {"days": {"type": "integer"}}, "required": []},
    )
    async def upcoming_bills(ctx: ToolContext, days: int = 14) -> str:
        if not _allowed():
            return NOT_YOU
        try:
            r = await budget.call("GET", "/api/recurring")
            kinds = {c["id"]: c["kind"] for c in await budget.categories()}
        except BudgetError as exc:
            return failed(exc)
        due = sorted((b for b in r.get("items", []) if b["active"] and not b["dismissed"]
                      and kinds.get(b["category_id"]) == "expense" and b["days_until"] <= days),
                     key=lambda b: b["days_until"])
        if not due:
            return f"The Budget app shows no bills due in the next {days} days."
        lines = []
        for b in due:
            when = ("today" if b["days_until"] == 0 else "tomorrow" if b["days_until"] == 1
                    else f"in {b['days_until']} days" if b["days_until"] > 0 else f"{-b['days_until']} days late")
            amount = money(b["amount_cents"]) + (" (varies)" if b.get("varies") else "")
            lines.append(f"- {b['merchant']}: {amount}, {b['label'].lower()}, due {b['next_date']} ({when})")
        total = sum(b["amount_cents"] for b in due if b["days_until"] >= 0)
        return f"Bills due in the next {days} days (about {money(total)}):\n" + "\n".join(lines)

    @registry.register(
        "unusual_charges",
        "Charges the Budget app's recent transactions flagged as out of the ordinary (a big first "
        "charge from a new merchant, or much more than a merchant usually charges).",
        {"type": "object", "properties": {}, "required": []},
    )
    async def unusual_charges(ctx: ToolContext) -> str:
        if not _allowed():
            return NOT_YOU
        try:
            await budget.unusual()          # catch up first
        except BudgetError as exc:
            return failed(exc)
        kept = json.loads(budget.memory.get(FLAGS) or "[]")
        cutoff = (budget.today() - timedelta(days=30)).isoformat()
        recent = [f for f in kept if f["date"] >= cutoff]
        if not recent:
            return "Nothing unusual in the last 30 days of bank transactions."
        return "Unusual charges, last 30 days:\n" + "\n".join(f"- {flag_line(f)}" for f in recent)

    @registry.register(
        "recategorize",
        "Change a transaction's category in the Budget app ('that Costco charge was gifts'). Finds it "
        "by merchant or words, narrowed by date and amount if given. 'all_from_merchant' changes every "
        "transaction from that merchant, now and in future.",
        {"type": "object", "properties": {
            "search": {"type": "string"}, "category": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "amount": {"type": "number", "description": "dollars"},
            "all_from_merchant": {"type": "boolean"},
        }, "required": ["search", "category"]},
    )
    async def recategorize(ctx: ToolContext, search: str, category: str, date: str = "",
                           amount: float | None = None, all_from_merchant: bool = False) -> str:
        if not _allowed():
            return NOT_YOU
        try:
            cat, cats = await budget.category(category)
            if not cat:
                return f"No single category matches '{category}'. Categories: " + ", ".join(c["name"] for c in cats)
            since = (budget.today() - timedelta(days=90)).isoformat()
            items = (await budget.transactions(q=search, **{"from": date or since, "to": date}, limit=50))["items"]
            if amount is not None:
                items = [t for t in items if abs(abs(t["amount_cents"]) - round(abs(amount) * 100)) <= 1]
            if not items:
                return f"No transaction matching '{search}'" + (f" on {date}" if date else " in the last 90 days") + "."
            if all_from_merchant:
                mids = {t["merchant_id"] for t in items if t.get("merchant_id")}
                if len(mids) != 1:
                    return "That matches more than one merchant: " + \
                        ", ".join(sorted({t.get('merchant') or t['description'] for t in items})) + ". Ask which."
                r = await budget.call("PATCH", f"/api/merchants/{mids.pop()}", {"category_id": cat["id"]})
                return f"Every {items[0].get('merchant')} transaction is now {cat['name']}" + \
                    (f" ({r['changed']} changed)." if isinstance(r.get("changed"), int) else ".")
            if len(items) > 1:
                return "Several match; ask which (date or amount):\n" + "\n".join(
                    f"- {t['date']} {t.get('merchant') or t['description']} {money(t['amount_cents'])}"
                    f" ({next((c['name'] for c in cats if c['id'] == t['category_id']), '?')})" for t in items[:8])
            t = items[0]
            await budget.call("PATCH", f"/api/transactions/{t['id']}", {"category_id": cat["id"]})
        except BudgetError as exc:
            return failed(exc)
        return f"Done: {t['date']} {t.get('merchant') or t['description']} {money(t['amount_cents'])} is now {cat['name']}."

    @registry.register(
        "add_cash_purchase",
        "Record a purchase that won't show up from the bank (cash) in the Budget app.",
        {"type": "object", "properties": {
            "description": {"type": "string", "description": "where or what, e.g. 'Farmers market'"},
            "amount": {"type": "number", "description": "dollars"},
            "category": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD; leave out for today"},
        }, "required": ["description", "amount"]},
    )
    async def add_cash_purchase(ctx: ToolContext, description: str, amount: float, category: str = "",
                                date: str = "") -> str:
        if not _allowed():
            return NOT_YOU
        body = {"date": date or budget.today().isoformat(), "description": description,
                "amount_cents": -round(abs(float(amount)) * 100), "account": "Cash"}
        try:
            if category:
                cat, cats = await budget.category(category)
                if not cat:
                    return f"No single category matches '{category}'. Categories: " + ", ".join(c["name"] for c in cats)
                body["category_id"] = cat["id"]
            await budget.call("POST", "/api/transactions", body)
        except BudgetError as exc:
            return failed(exc)
        return f"Added to the Budget app: {money(body['amount_cents'])} cash at {description} on {body['date']}" + \
            (f", {category}." if category else ".")


class BudgetWatch:
    """From the scheduler: every CHECK_EVERY, look for unusual charges and send them to the phone."""

    def __init__(self, budget: Budget, push):
        self.budget, self.push = budget, push     # push: async (text) -> None, or None
        self._next = 0.0
        self._task: asyncio.Task | None = None

    def tick(self) -> None:
        if not self.budget.enabled or (self._task and not self._task.done()) or time.monotonic() < self._next:
            return
        self._next = time.monotonic() + CHECK_EVERY
        self._task = asyncio.ensure_future(self.check())

    async def check(self) -> None:
        try:
            flagged = await self.budget.unusual()
        except BudgetError as exc:
            log.info("Budget check failed: %s", exc)
            return
        except Exception:
            log.exception("Budget check failed")
            return
        for f in flagged:
            log.info("Unusual charge: %s", flag_line(f))
        if flagged and self.push:
            await self.push("Unusual charge" + ("s" if len(flagged) > 1 else "") + ":\n" +
                            "\n".join(flag_line(f) for f in flagged))
