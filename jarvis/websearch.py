"""Web search for Jarvis.

With SEARXNG_URL set, your own SearXNG searches the whole web. Without it, Google News search
and Wikipedia's search API, both keyless and stable. (Scraping DuckDuckGo or Bing doesn't work
from a server: one shows a bot check, the other quietly returns unrelated results.)
read_article then opens a result for the details.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import urllib.parse

from .http import HttpError, get_text
from .tools import ToolContext

log = logging.getLogger(__name__)


async def _news(query: str, limit: int) -> list[dict]:
    from .sources import parse_feed

    q = urllib.parse.quote(query)
    _, body = await get_text(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en")
    items = await asyncio.to_thread(parse_feed, body) or []
    return [{"title": html.unescape(i["title"]), "url": i.get("url", ""), "snippet": i.get("summary", "")}
            for i in items[:limit]]


async def _searxng(base: str, query: str, limit: int) -> list[dict]:
    from .http import get_json

    data = await get_json(f"{base}/search?q={urllib.parse.quote_plus(query)}&format=json&language=en-US")
    return [{"title": r.get("title", ""), "url": r.get("url", ""), "snippet": (r.get("content") or "")[:300]}
            for r in (data or {}).get("results", [])[:limit] if r.get("url")]


async def _wikipedia(query: str, limit: int) -> list[dict]:
    from .http import get_json

    data = await get_json("https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit="
                          f"{limit}&srsearch={urllib.parse.quote_plus(query)}",
                          headers={"User-Agent": "jarvis-assistant/1.0 (personal home assistant)"})
    out = []
    for r in (data or {}).get("query", {}).get("search", []):
        title = r.get("title", "")
        snippet = html.unescape(re.sub(r"<[^>]+>", "", r.get("snippet", "")))
        out.append({"title": f"{title} (Wikipedia)", "snippet": snippet,
                    "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))})
    return out


async def search(query: str, limit: int = 6, searxng_url: str = "") -> tuple[str, list[dict]]:
    """(where the results came from, results). Your SearXNG if set up; otherwise recent news
    plus Wikipedia. Raises HttpError only if nothing answered."""
    errors = []
    if searxng_url:
        try:
            results = await _searxng(searxng_url, query, limit)
            if results:
                return "the web (SearXNG)", results
            errors.append("SearXNG: no results")
        except HttpError as exc:
            errors.append(f"SearXNG: {exc}")
    news, wiki = await asyncio.gather(_news(query, limit), _wikipedia(query, 3), return_exceptions=True)
    results, names = [], []
    for name, got in (("Google News", news), ("Wikipedia", wiki)):
        if isinstance(got, Exception):
            errors.append(f"{name}: {got}")
        elif got:
            results += got
            names.append(name)
    if results:
        return " and ".join(names), results
    log.warning("Web search for %r failed: %s", query, "; ".join(errors))
    raise HttpError("; ".join(errors) or "no results")


def register_search_tools(registry, settings=None) -> None:
    searxng_url = getattr(settings, "searxng_url", "")

    @registry.register(
        "web_search",
        "Search the web for anything current or that you don't know: patch notes, release dates, "
        "scores, prices, how-tos, who someone is, opening hours. Returns results with addresses; "
        "then use read_article on the best one for the details before answering.",
        {"type": "object", "properties": {"query": {"type": "string", "description": "What to search for"}},
         "required": ["query"]},
    )
    async def web_search(ctx: ToolContext, query: str) -> str:
        try:
            engine, results = await search(query, searxng_url=searxng_url)
        except HttpError as exc:
            return f"The search didn't work ({exc}). Tell the user it failed; don't guess."
        lines = [f"- {r['title']} <{r['url']}>" + (f": {r['snippet']}" if r["snippet"] else "") for r in results]
        note = ("" if "SearXNG" in engine else
                "\n(News links may not open with read_article; if one doesn't, answer from the headlines "
                "and say they're headlines.)")
        return f"Results from {engine} for '{query}':\n" + "\n".join(lines) + note
