import asyncio

from jarvis import websearch

NEWS = """<?xml version="1.0"?><rss><channel>
<item><title>Patch 11.2 notes: new raid and class changes - Wowhead</title><link>https://news.google.com/rss/articles/abc</link></item>
</channel></rss>"""


def fake_web(monkeypatch, searx=None, fail=()):
    from jarvis import http
    from jarvis.http import HttpError

    async def get_text(url, timeout=12, limit=0):
        if "news" in fail:
            raise HttpError("503")
        return url, NEWS

    async def get_json(url, headers=None, verify=True, timeout=10):
        if "wikipedia" in url:
            if "wiki" in fail:
                raise HttpError("503")
            return {"query": {"search": [{"title": "World of Warcraft", "snippet": "an <span>MMORPG</span>"}]}}
        if "searx" in fail:
            raise HttpError("couldn't reach searx")
        return searx
    monkeypatch.setattr(websearch, "get_text", get_text)
    monkeypatch.setattr(http, "get_json", get_json)


def test_without_searxng_uses_news_and_wikipedia(monkeypatch):
    fake_web(monkeypatch)
    where, results = asyncio.run(websearch.search("wow patch notes"))
    assert where == "Google News and Wikipedia"
    assert results[0]["title"].startswith("Patch 11.2 notes")
    assert results[-1] == {"title": "World of Warcraft (Wikipedia)", "snippet": "an MMORPG",
                           "url": "https://en.wikipedia.org/wiki/World_of_Warcraft"}


def test_searxng_first_when_set_up(monkeypatch):
    fake_web(monkeypatch, searx={"results": [{"title": "Patch notes", "url": "https://worldofwarcraft.blizzard.com/x",
                                              "content": "Everything new."}]})
    where, results = asyncio.run(websearch.search("wow patch notes", searxng_url="http://searx:8080"))
    assert where == "the web (SearXNG)" and results[0]["url"] == "https://worldofwarcraft.blizzard.com/x"


def test_searxng_down_falls_back(monkeypatch):
    fake_web(monkeypatch, fail={"searx"})
    where, _ = asyncio.run(websearch.search("wow", searxng_url="http://searx:8080"))
    assert where == "Google News and Wikipedia"


def test_everything_down_is_reported_not_guessed(monkeypatch):
    import pytest
    from jarvis.http import HttpError
    fake_web(monkeypatch, fail={"news", "wiki"})
    with pytest.raises(HttpError):
        asyncio.run(websearch.search("wow"))


def test_jarvis_has_the_search_tool_and_knows_he_can_use_it(tmp_path):
    from test_core import make
    j, _ = make(tmp_path, [])
    assert "web_search" in j.registry.names()
    persona = open("persona.md").read()
    assert "You CAN use the internet" in persona and "browse websites" not in persona
