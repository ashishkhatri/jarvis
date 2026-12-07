import asyncio

from jarvis import websearch
from jarvis.websearch import parse_bing, parse_duckduckgo

DDG = """<div class="result results_links results_links_deep web-result">
<h2 class="result__title"><a rel="nofollow" class="result__a"
 href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fworldofwarcraft.blizzard.com%2Fen-us%2Fnews%2F1%2Fpatch-notes&amp;rut=abc">
World of <b>Warcraft</b> Patch Notes</a></h2>
<a class="result__snippet" href="//duckduckgo.com/l/?uddg=x">The latest <b>patch</b> brings new raids and class tuning.</a>
</div>
<div class="result results_links"><h2 class="result__title"><a class="result__a"
 href="https://duckduckgo.com/y.js?ad_provider=x">An ad</a></h2></div>
<div class="result"><h2><a class="result__a" href="https://www.wowhead.com/news/patch">Wowhead: Patch overview</a></h2>
<a class="result__snippet">Everything in the new patch.</a></div>"""

BING = """<ol id="b_results"><li class="b_algo"><h2><a href="https://www.wowhead.com/news/patch-11">Patch 11 notes - Wowhead</a></h2>
<div class="b_caption"><p>All the <strong>changes</strong> in patch 11.</p></div></li>
<li class="b_ad"><h2><a href="https://ads.example/x">Ad</a></h2></li>
<li class="b_algo"><h2><a href="https://us.forums.blizzard.com/x">Forum thread</a></h2><div><p>Discussion.</p></div></li></ol>"""


def test_duckduckgo_results_with_real_addresses_and_no_ads():
    out = parse_duckduckgo(DDG)
    assert [r["url"] for r in out] == [
        "https://worldofwarcraft.blizzard.com/en-us/news/1/patch-notes", "https://www.wowhead.com/news/patch"]
    assert out[0]["title"] == "World of Warcraft Patch Notes"
    assert "new raids" in out[0]["snippet"]


def test_bing_results_skip_ads():
    out = parse_bing(BING)
    assert [r["title"] for r in out] == ["Patch 11 notes - Wowhead", "Forum thread"]
    assert out[0]["snippet"] == "All the changes in patch 11."


def test_falls_back_to_the_next_engine(monkeypatch):
    from jarvis.http import HttpError

    async def fake_get(url, timeout=12, limit=0):
        if "duckduckgo" in url:
            raise HttpError("403 Forbidden")
        return url, BING
    monkeypatch.setattr(websearch, "get_text", fake_get)
    engine, results = asyncio.run(websearch.search("wow patch notes"))
    assert engine == "Bing" and results[0]["url"].startswith("https://www.wowhead.com")


def test_jarvis_has_the_search_tool_and_knows_he_can_use_it(tmp_path):
    from test_core import make
    j, _ = make(tmp_path, [])
    assert "web_search" in j.registry.names()
    persona = open("persona.md").read()
    assert "You CAN use the internet" in persona and "browse websites" not in persona
