"""Web search for Jarvis: no account or API key needed.

Tries DuckDuckGo's plain-HTML results page, then Bing's, then Google News search. Each gives a
short list of results (title, address, snippet); read_article then opens one for the details.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import urllib.parse
from html.parser import HTMLParser

from .http import HttpError, get_text
from .tools import ToolContext

log = logging.getLogger(__name__)


class _Results(HTMLParser):
    """Collects result links and their snippets from a search page.

    link_test(tag, attrs) says whether an <a> is a result title; snippet_test whether an element
    starts a snippet."""

    def __init__(self, link_test, snippet_test):
        super().__init__(convert_charrefs=True)
        self.link_test, self.snippet_test = link_test, snippet_test
        self.results: list[dict] = []
        self._in_link = self._in_snip = 0
        self._snip_tag = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and self.link_test(tag, a) and a.get("href"):
            self.results.append({"title": "", "url": a["href"], "snippet": ""})
            self._in_link = 1
        elif self.results and self.snippet_test(tag, a) and not self._in_snip:
            self._in_snip, self._snip_tag = 1, tag
        elif self._in_snip and tag == self._snip_tag:
            self._in_snip += 1

    def handle_endtag(self, tag):
        if tag == "a" and self._in_link:
            self._in_link = 0
        elif self._in_snip and tag == self._snip_tag:
            self._in_snip -= 1

    def handle_data(self, data):
        if self._in_link:
            self.results[-1]["title"] += data
        elif self._in_snip:
            self.results[-1]["snippet"] += data


def _clean(results: list[dict], limit: int) -> list[dict]:
    out, seen = [], set()
    for r in results:
        title = " ".join(r["title"].split())
        url = r["url"]
        if not title or not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        out.append({"title": title, "url": url, "snippet": " ".join(r["snippet"].split())[:300]})
    return out[:limit]


def parse_duckduckgo(page: str, limit: int = 6) -> list[dict]:
    p = _Results(lambda t, a: "result__a" in a.get("class", ""),
                 lambda t, a: "result__snippet" in a.get("class", ""))
    p.feed(page)
    for r in p.results:  # links go through a redirect: //duckduckgo.com/l/?uddg=<real address>
        q = urllib.parse.parse_qs(urllib.parse.urlparse(r["url"]).query)
        if "uddg" in q:
            r["url"] = q["uddg"][0]
        # ads point back into duckduckgo itself
        if "duckduckgo.com" in urllib.parse.urlparse(r["url"]).netloc:
            r["url"] = ""
    return _clean(p.results, limit)


def parse_bing(page: str, limit: int = 6) -> list[dict]:
    # titles are <li class="b_algo"><h2><a href=...>; snippets are the <p> after them
    state = {"algo": False, "h2": False}

    def link(t, a):
        return state["h2"]

    class P(_Results):
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "li":
                state["algo"] = "b_algo" in a.get("class", "")
            if tag == "h2" and state["algo"]:
                state["h2"] = True
            super().handle_starttag(tag, attrs)

        def handle_endtag(self, tag):
            if tag == "h2":
                state["h2"] = False
            super().handle_endtag(tag)

    p = P(link, lambda t, a: t == "p" and state["algo"])
    p.feed(page)
    return _clean(p.results, limit)


async def _news(query: str, limit: int) -> list[dict]:
    from .sources import parse_feed

    q = urllib.parse.quote(query)
    _, body = await get_text(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en")
    items = await asyncio.to_thread(parse_feed, body) or []
    return [{"title": html.unescape(i["title"]), "url": i.get("url", ""), "snippet": i.get("summary", "")}
            for i in items[:limit]]


async def search(query: str, limit: int = 6) -> tuple[str, list[dict]]:
    """(which engine answered, results). Raises HttpError only if every engine failed."""
    q = urllib.parse.quote_plus(query)
    attempts = [
        ("DuckDuckGo", f"https://html.duckduckgo.com/html/?q={q}", parse_duckduckgo),
        ("Bing", f"https://www.bing.com/search?q={q}&setlang=en-US", parse_bing),
    ]
    errors = []
    for name, url, parse in attempts:
        try:
            _, page = await get_text(url)
            results = await asyncio.to_thread(parse, page, limit)
            if results:
                return name, results
            errors.append(f"{name}: no results on the page")
        except HttpError as exc:
            errors.append(f"{name}: {exc}")
    try:
        results = await _news(query, limit)
        if results:
            return "Google News", results
    except HttpError as exc:
        errors.append(f"Google News: {exc}")
    log.warning("Web search for %r failed: %s", query, "; ".join(errors))
    raise HttpError("; ".join(errors) or "no results")


def register_search_tools(registry) -> None:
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
            engine, results = await search(query)
        except HttpError as exc:
            return f"The search didn't work ({exc}). Tell the user it failed; don't guess."
        lines = [f"- {r['title']} <{r['url']}>" + (f": {r['snippet']}" if r["snippet"] else "") for r in results]
        return f"Results from {engine} for '{query}':\n" + "\n".join(lines)
