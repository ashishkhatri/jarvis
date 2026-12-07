"""Interests Jarvis learns from conversation (games, stocks, crypto, topics), for the briefing.

Nobody has to list them: the after-exchange memory pass notices ongoing interests (a game the
user plays, a stock they follow) and adds them; "less crypto" or "I've stopped playing WoW"
removes them. Each interest becomes part of the briefing:
- a stock: price and the day's change (stooq.com, no key needed)
- a cryptocurrency: price and 24-hour change (CoinGecko, no key needed)
- a game, team or topic: the day's top news (Google News search feed)
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import urllib.parse
from datetime import datetime, timezone

from .http import HttpError, get_json, get_text
from .sources import parse_feed
from .tools import ToolContext

log = logging.getLogger(__name__)

KINDS = ("game", "stock", "crypto", "topic")
SCHEMA = """
CREATE TABLE IF NOT EXISTS interests (
    id       INTEGER PRIMARY KEY,
    topic    TEXT NOT NULL,              -- 'World of Warcraft', 'Nvidia', 'Bitcoin'
    kind     TEXT NOT NULL DEFAULT 'topic',
    symbol   TEXT NOT NULL DEFAULT '',   -- 'NVDA' for a stock, 'bitcoin' for a coin
    origin   TEXT NOT NULL DEFAULT 'learned',   -- learned | you
    created  TEXT NOT NULL
);
"""
COINS = {"btc": "bitcoin", "eth": "ethereum", "sol": "solana", "doge": "dogecoin", "xrp": "ripple",
         "ada": "cardano", "ltc": "litecoin", "dot": "polkadot", "avax": "avalanche-2", "link": "chainlink"}


def ensure_schema(memory) -> None:
    memory._db.executescript(SCHEMA)


def all_interests(memory) -> list[dict]:
    return [dict(r) for r in memory._query("SELECT * FROM interests ORDER BY kind, topic")]


def add_interest(memory, topic: str, kind: str = "topic", symbol: str = "", origin: str = "learned") -> int | None:
    """Adds it unless it's already there (by topic or symbol). Returns the new id, or None."""
    topic = topic.strip()
    kind = kind if kind in KINDS else "topic"
    symbol = symbol.strip()
    if kind == "crypto":
        symbol = COINS.get(symbol.lower(), symbol.lower() or topic.lower())
    elif kind == "stock":
        symbol = symbol.upper()
    for i in all_interests(memory):
        if i["topic"].lower() == topic.lower() or (symbol and i["symbol"].lower() == symbol.lower()):
            return None
    return memory._exec("INSERT INTO interests(topic, kind, symbol, origin, created) VALUES (?, ?, ?, ?, ?)",
                        (topic, kind, symbol, origin, datetime.now(timezone.utc).isoformat(timespec="seconds"))).lastrowid


def remove_interest(memory, topic: str) -> list[str]:
    gone = [i for i in all_interests(memory)
            if topic.lower() in (i["topic"].lower(), i["symbol"].lower()) or topic.lower() in i["topic"].lower()]
    for i in gone:
        memory._exec("DELETE FROM interests WHERE id=?", (i["id"],))
    return [i["topic"] for i in gone]


# --- what each interest brings to the briefing ------------------------------------------
async def stock_quotes(symbols: list[str]) -> dict[str, dict]:
    """symbol -> {price, change_pct} from stooq's free CSV (US tickers)."""
    if not symbols:
        return {}
    q = "+".join(f"{s.lower()}.us" for s in symbols)
    _, body = await get_text(f"https://stooq.com/q/l/?s={q}&f=sd2t2ohlcp&h&e=csv")
    out = {}
    for row in csv.DictReader(io.StringIO(body)):
        prev_key = next((k for k in row if k and "prev" in k.lower()), "Open")
        try:
            close, prev = float(row["Close"]), float(row.get(prev_key) or row.get("Open") or 0)
        except (KeyError, ValueError, TypeError):
            continue  # unknown symbols come back as N/D
        sym = row["Symbol"].split(".")[0].upper()
        out[sym] = {"price": close, "change_pct": (close - prev) / prev * 100 if prev else None}
    return out


async def crypto_quotes(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    data = await get_json("https://api.coingecko.com/api/v3/simple/price?ids=" + ",".join(ids) +
                          "&vs_currencies=usd&include_24hr_change=true")
    return {k: {"price": v.get("usd"), "change_pct": v.get("usd_24h_change")} for k, v in (data or {}).items()}


async def topic_news(topic: str, limit: int = 3) -> list[dict]:
    q = urllib.parse.quote(f"{topic} when:1d")
    _, body = await get_text(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en")
    items = await asyncio.to_thread(parse_feed, body) or []
    for i in items:  # Google News titles end with " - Source"
        if " - " in i["title"]:
            i["title"], i["source"] = i["title"].rsplit(" - ", 1)
    return items[:limit]


async def briefing_lines(memory) -> list[str]:
    """One block per interest: prices for stocks and coins, top stories for the rest."""
    items = all_interests(memory)
    if not items:
        return []
    stocks = [i for i in items if i["kind"] == "stock" and i["symbol"]]
    coins = [i for i in items if i["kind"] == "crypto" and i["symbol"]]
    others = [i for i in items if i["kind"] in ("game", "topic")]

    async def safe(coro, default):
        try:
            return await coro
        except (HttpError, Exception) as exc:
            log.info("Interest feed failed: %s", exc)
            return default

    sq, cq, *news = await asyncio.gather(
        safe(stock_quotes([s["symbol"] for s in stocks]), {}),
        safe(crypto_quotes([c["symbol"] for c in coins]), {}),
        *(safe(topic_news(o["topic"]), []) for o in others))
    lines = []

    def move(q):
        pct = q.get("change_pct")
        return "" if pct is None else f", {'up' if pct >= 0 else 'down'} {abs(pct):.1f}%"

    for s in stocks:
        q = sq.get(s["symbol"])
        lines.append(f"- {s['topic']} ({s['symbol']}): " + (f"${q['price']:,.2f}{move(q)}" if q else "price unavailable"))
    for c in coins:
        q = cq.get(c["symbol"])
        lines.append(f"- {c['topic']}: " + (f"${q['price']:,.2f}{move(q)} in 24 hours" if q and q.get("price") else "price unavailable"))
    for o, stories in zip(others, news):
        if stories:
            lines.append(f"- {o['topic']}: " + " | ".join(f"{n['title']} ({n.get('source', '')})" for n in stories))
    return lines


def register_interest_tools(registry, memory) -> None:
    ensure_schema(memory)

    @registry.register(
        "set_interest",
        "Add or remove one of the user's interests, which shape the morning briefing. Most are learned "
        "automatically; use this when they say so ('follow Nvidia', 'I stopped playing WoW', 'less crypto'). "
        "kind: game, stock (symbol = ticker), crypto (symbol = e.g. bitcoin), or topic.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "remove"]},
                "topic": {"type": "string"},
                "kind": {"type": "string", "enum": list(KINDS)},
                "symbol": {"type": "string"},
            },
            "required": ["action", "topic"],
        },
    )
    def set_interest(ctx: ToolContext, action: str, topic: str, kind: str = "topic", symbol: str = "") -> str:
        if action == "remove":
            gone = remove_interest(ctx.memory, topic)
            return f"Removed: {', '.join(gone)}." if gone else f"'{topic}' wasn't one of their interests."
        new = add_interest(ctx.memory, topic, kind, symbol, origin="you")
        return f"Added {topic} to their interests." if new else f"{topic} is already one of their interests."
