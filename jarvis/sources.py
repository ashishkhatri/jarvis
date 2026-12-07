"""News sources the user curates, and a reader that gets headlines out of any of them.

A source is just a web address in a section (local, national, international, sports...).
The reader works out what kind it is:
- an RSS or Atom feed (news sites, podcasts): headlines come straight from it;
- a web page that points to a feed: it follows the pointer;
- any other page: it reads the page's links and keeps the ones that look like articles
  (Community Impact has no feed, for example).
Headlines are cached for 20 minutes, so asking twice doesn't fetch twice.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from .http import HttpError, get_text
from .tools import ToolContext

log = logging.getLogger(__name__)

SECTIONS = {
    "local": "Local news",
    "national": "National news",
    "international": "International news",
    "sports": "Sports headlines",
    "other": "Other",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id       INTEGER PRIMARY KEY,
    section  TEXT NOT NULL,
    name     TEXT NOT NULL,
    url      TEXT NOT NULL,
    keep     TEXT NOT NULL DEFAULT '',   -- only links whose address contains this (e.g. a region)
    enabled  INTEGER NOT NULL DEFAULT 1,
    added    TEXT NOT NULL
);
"""

# Filled in on first start; everything here can be changed on the Sources page.
DEFAULT_SOURCES = [
    ("local", "Community Impact: Pearland, Friendswood, Manvel",
     "https://communityimpact.com/pearland-friendswood-manvel/", "pearland-friendswood-manvel"),
    ("local", "Community Impact: Houston", "https://communityimpact.com/houston/", "/houston/"),
    ("national", "NewsNation", "https://www.newsnationnow.com/feed/", ""),
    ("national", "Breaking Points",
     "https://www.omnycontent.com/d/playlist/e73c998e-6e60-432f-8610-ae210140c5b1/e7fd5ae7-7621-4e41-9b85-"
     "b0ab0164b634/4c1a5135-4197-47c9-b19b-b0ab0164b667/podcast.rss", ""),
    ("international", "Reuters World (via Google News)",
     "https://news.google.com/rss/search?q=when:1d+source:reuters+world&hl=en-US&gl=US&ceid=US:en", ""),
    ("international", "BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", ""),
    ("sports", "ESPN top headlines", "https://www.espn.com/espn/rss/news", ""),
]
CACHE_SECONDS = 20 * 60


def ensure_schema(memory) -> None:
    memory._db.executescript(SCHEMA)
    if not memory.get("sources_seeded"):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for section, name, url, keep in DEFAULT_SOURCES:
            memory._exec("INSERT INTO sources(section, name, url, keep, added) VALUES (?, ?, ?, ?, ?)",
                         (section, name, url, keep, now))
        memory.put("sources_seeded", "1")


def all_sources(memory, enabled_only: bool = False) -> list[dict]:
    rows = memory._query("SELECT * FROM sources" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY section, id")
    return [dict(r) for r in rows]


# --- reading ----------------------------------------------------------------------
def _text(el, *names) -> str:
    for n in names:
        found = el.find(n)
        if found is not None and (found.text or "").strip():
            return html.unescape(re.sub(r"<[^>]+>", "", found.text)).strip()
    return ""


def _when(raw: str) -> str | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_feed(body: str) -> list[dict] | None:
    """Items from an RSS or Atom feed, or None if this isn't a feed."""
    head = body.lstrip()[:500].lower()
    if not (head.startswith("<?xml") or "<rss" in head or "<feed" in head):
        return None
    try:
        root = ET.fromstring(body.encode("utf-8", "replace") if isinstance(body, str) else body)
    except ET.ParseError:
        # some feeds have stray characters; strip control characters and retry
        try:
            root = ET.fromstring(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", body).encode())
        except ET.ParseError:
            return None
    atom = "{http://www.w3.org/2005/Atom}"
    out = []
    for item in root.iter("item"):
        out.append({"title": _text(item, "title"), "url": _text(item, "link", "guid"),
                    "summary": _text(item, "description")[:300], "at": _when(_text(item, "pubDate", "{http://purl.org/dc/elements/1.1/}date"))})
    for entry in root.iter(f"{atom}entry"):
        link = entry.find(f"{atom}link")
        out.append({"title": _text(entry, f"{atom}title"), "url": link.get("href", "") if link is not None else "",
                    "summary": _text(entry, f"{atom}summary", f"{atom}content")[:300],
                    "at": _when(_text(entry, f"{atom}updated", f"{atom}published"))})
    for x in out:  # podcast episode titles often start with a date: "12/5/26: ..."
        x["title"] = re.sub(r"^\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*[:\-|]\s*", "", x["title"])
    return [x for x in out if x["title"]]


class _Links(HTMLParser):
    """Collects <a href> links with their visible text, and <link rel=alternate> feed pointers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.feeds: list[str] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "alternate" in (a.get("rel") or "") and "xml" in (a.get("type") or ""):
            self.feeds.append(a.get("href", ""))
        elif tag == "a" and a.get("href"):
            self._href, self._buf = a["href"], []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._buf).split())))
            self._href = None


def page_headlines(base: str, body: str, keep: str = "") -> tuple[list[dict], list[str]]:
    """(article links from a page, feed addresses it points to)."""
    p = _Links()
    try:
        p.feed(body)
    except Exception:  # broken HTML: use whatever was read
        pass
    host = urlparse(base).netloc
    seen, out = set(), []
    for href, text in p.links:
        url = urljoin(base, href).split("#")[0]
        u = urlparse(url)
        slug = u.path.rstrip("/").rsplit("/", 1)[-1]
        # article-looking: same site, a long hyphenated slug or a dated path, a sentence-like title
        if u.netloc != host or len(text) < 25 or len(text) > 220 or url in seen:
            continue
        if not (slug.count("-") >= 3 or re.search(r"/20\d\d/", u.path)):
            continue
        if keep and keep not in url:
            continue
        if re.search(r"/(?:sponsored|tag|category|author|page)/", u.path):
            continue
        seen.add(url)
        out.append({"title": text, "url": url, "summary": "", "at": None})
    return out[:25], [urljoin(base, f) for f in p.feeds if f]


class Reader:
    def __init__(self):
        self._cache: dict[str, tuple[float, list[dict]]] = {}

    async def headlines(self, url: str, keep: str = "", limit: int = 12) -> list[dict]:
        hit = self._cache.get(url + "|" + keep)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1][:limit]
        final, body = await get_text(url)
        # Parsing a big page takes real CPU time: do it off the main loop, which also carries
        # the hands-free audio. (Done inline, it delayed 'Hey Jarvis' by 10+ seconds.)
        items = await asyncio.to_thread(parse_feed, body)
        if items is None:
            items, feeds = await asyncio.to_thread(page_headlines, final, body, keep)
            if not items and feeds:  # the page points to its feed
                _, fbody = await get_text(feeds[0])
                items = await asyncio.to_thread(parse_feed, fbody) or []
        if keep:
            items = [i for i in items if keep in i["url"]] or items
        self._cache[url + "|" + keep] = (time.monotonic(), items)
        return items[:limit]

    async def section(self, memory, section: str, limit: int = 8) -> list[dict]:
        """Headlines from every enabled source in a section, newest first, with the source named."""
        sources = [s for s in all_sources(memory, enabled_only=True) if s["section"] == section]

        async def one(s):
            try:
                return [{**i, "source": s["name"]} for i in await self.headlines(s["url"], s["keep"], limit)]
            except (HttpError, Exception) as exc:  # one bad source mustn't spoil the section
                log.info("Source %s failed: %s", s["name"], exc)
                return [{"title": f"(couldn't read {s['name']}: {exc})", "url": "", "source": s["name"],
                         "error": True, "at": None, "summary": ""}]

        results = await asyncio.gather(*(one(s) for s in sources))
        out, seen = [], set()
        for items in results:
            for i in items:
                key = re.sub(r"\W+", "", i["title"].lower())[:60]
                if key not in seen:
                    seen.add(key)
                    out.append(i)
        return out


def register_source_tools(registry, memory, reader: Reader) -> None:
    ensure_schema(memory)

    @registry.register(
        "read_headlines",
        "Current headlines from the user's chosen sources. 'section': local, national, international, "
        "sports or other. Use for 'what's the news?', 'anything happening in Houston?'.",
        {"type": "object", "properties": {"section": {"type": "string", "enum": list(SECTIONS)}},
         "required": ["section"]},
    )
    async def read_headlines(ctx: ToolContext, section: str) -> str:
        items = await reader.section(ctx.memory, section)
        if not items:
            return f"No sources set up for {SECTIONS.get(section, section)}."
        return "\n".join(f"- {i['title']} ({i['source']}){' ' + i['url'] if i['url'] else ''}" for i in items[:20])

    @registry.register(
        "read_article",
        "Read an article from a headline's address, for 'tell me more about that story'. Returns the text.",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
    )
    async def read_article(ctx: ToolContext, url: str) -> str:
        try:
            _, body = await get_text(url)
        except HttpError as exc:
            return f"Couldn't open it: {exc}"
        text = await asyncio.to_thread(article_text, body)
        return text[:6000] or "Couldn't find the article text on that page."


def article_text(body: str) -> str:
    """The readable paragraphs of a page, roughly: text inside <p> tags, long enough to be prose."""
    body = re.sub(r"(?is)<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", body)
    paras = re.findall(r"(?is)<p[^>]*>(.*?)</p>", body)
    out = []
    for p in paras:
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", p)).split())
        if len(text) > 60:
            out.append(text)
    return "\n\n".join(out)
