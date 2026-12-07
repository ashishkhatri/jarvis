import asyncio
from zoneinfo import ZoneInfo

from jarvis import gamestats
from jarvis.gamestats import GameStats, render_game

CHI = ZoneInfo("America/Chicago")
TEAMS = {"sports": [{"leagues": [{"teams": [
    {"team": {"id": "10", "displayName": "Houston Rockets", "shortDisplayName": "Rockets", "name": "Rockets",
              "abbreviation": "HOU", "location": "Houston"}},
    {"team": {"id": "21", "displayName": "Phoenix Suns", "shortDisplayName": "Suns", "name": "Suns",
              "abbreviation": "PHX", "location": "Phoenix"}}]}]}]}


def comp(state="post", completed=True):
    return {"competitors": [
        {"homeAway": "home", "team": {"displayName": "Houston Rockets"}, "score": "121", "winner": True},
        {"homeAway": "away", "team": {"displayName": "Phoenix Suns"}, "score": "110", "winner": False}],
        "status": {"type": {"state": state, "completed": completed, "shortDetail": "Final"}}}


SCHEDULE = {"events": [{"id": "401937096", "date": "2026-12-06T20:30Z", "competitions": [comp()]}]}
# the shape of ESPN's summary, as checked live on the server
SUMMARY = {"header": {"competitions": [comp()]}, "boxscore": {"players": [
    {"team": {"displayName": "Phoenix Suns"}, "statistics": [{
        "labels": ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK", "OREB", "DREB", "PF", "+/-"],
        "athletes": [
            {"athlete": {"displayName": "Miles Bridges"}, "stats": ["27", "13", "3-10", "3-4", "2-2", "8", "2", "2", "2", "0", "0", "1", "7", "-5"]},
            {"athlete": {"displayName": "Dillon Brooks"}, "stats": ["36", "32", "14-24", "3-6", "1-1", "2", "0", "3", "0", "0", "1", "1", "3", "-6"]},
            {"athlete": {"displayName": "Bench Guy"}, "stats": []}]}]}]}}


def test_box_score_lists_players_by_points():
    text = render_game(SUMMARY, SCHEDULE["events"][0], True, "basketball", CHI)
    assert text.splitlines()[0].startswith("Phoenix Suns 110 vs Houston Rockets 121 (final); Houston Rockets won")
    brooks, bridges = text.index("Dillon Brooks"), text.index("Miles Bridges")
    assert brooks < bridges and "PTS 32, REB 2, AST 0, FG 14-24, 3PT 3-6" in text
    assert "Bench Guy" not in text  # didn't play


def test_team_lookup_and_latest_game(monkeypatch):
    async def get_json(url, headers=None, verify=True, timeout=10):
        if url.endswith("/teams?limit=1000"):
            return TEAMS if "/nba/" in url else {"sports": [{"leagues": [{"teams": []}]}]}
        if "/schedule" in url:
            return SCHEDULE
        if "/summary" in url:
            assert "event=401937096" in url
            return SUMMARY
        raise AssertionError(url)
    monkeypatch.setattr(gamestats, "get_json", get_json)
    text = asyncio.run(GameStats().game("rockets", tz=CHI))
    assert "Dillon Brooks" in text and "Houston Rockets 121" in text
    assert "Couldn't find a team" in asyncio.run(GameStats().game("nonexistent fc", tz=CHI))


def test_scoreboard(monkeypatch):
    async def get_json(url, headers=None, verify=True, timeout=10):
        return {"events": [{"date": "2026-12-06T20:30Z", "competitions": [comp()]}]}
    monkeypatch.setattr(gamestats, "get_json", get_json)
    text = asyncio.run(GameStats().scores("nba", "yesterday", CHI))
    assert "- Phoenix Suns 110 vs Houston Rockets 121 (final); Houston Rockets won" in text


def test_football_categories_keep_the_top_five():
    summary = {"header": {"competitions": [comp()]}, "boxscore": {"players": [{"team": {"displayName": "Houston Texans"},
               "statistics": [{"text": "Houston Defense", "labels": ["TOT", "SOLO"],
                               "athletes": [{"athlete": {"displayName": f"Player {i}"}, "stats": [str(10 - i), "1"]}
                                            for i in range(9)]}]}]}}
    text = render_game(summary, SCHEDULE["events"][0], True, "football", CHI)
    assert "Player 4" in text and "Player 5" not in text and "Houston Defense:" in text
