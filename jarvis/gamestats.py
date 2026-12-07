"""Scores and box scores from ESPN's public data service: no web pages, no key.

game_stats: one team's latest (or live) game with every player's line.
scores: all of a league's games on a day.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .feeds import ESPN, _local
from .http import HttpError, get_json
from .tools import ToolContext

log = logging.getLogger(__name__)

LEAGUES = {  # what the user might say -> (sport, league)
    "nba": ("basketball", "nba"), "nfl": ("football", "nfl"), "mlb": ("baseball", "mlb"),
    "nhl": ("hockey", "nhl"), "wnba": ("basketball", "wnba"), "mls": ("soccer", "usa.1"),
    "college football": ("football", "college-football"), "ncaaf": ("football", "college-football"),
    "college basketball": ("basketball", "mens-college-basketball"), "ncaab": ("basketball", "mens-college-basketball"),
}
SEARCH_ORDER = ["nba", "nfl", "mlb", "nhl", "college football", "college basketball", "wnba", "mls"]
# columns worth saying first, by sport; other columns are still given
PER_BLOCK = 5  # players per category (passing, rushing...) outside basketball
KEY_COLUMNS = {"basketball": ["PTS", "REB", "AST", "FG", "3PT", "STL", "BLK", "MIN", "+/-"]}


class GameStats:
    def __init__(self):
        self._teams: dict[str, list[dict]] = {}

    async def _teams_of(self, key: str) -> list[dict]:
        if key not in self._teams:
            sport, league = LEAGUES[key]
            data = await get_json(f"{ESPN}/{sport}/{league}/teams?limit=1000")
            self._teams[key] = [t["team"] for lg in (data or {}).get("sports", [{}])[0].get("leagues", [])
                                for t in lg.get("teams", [])]
        return self._teams[key]

    async def find_team(self, name: str, league: str = "") -> list[tuple[str, dict]]:
        """(league key, team) pairs matching a name, best matches first."""
        q = name.lower().strip()
        keys = [league.lower()] if league.lower() in LEAGUES else SEARCH_ORDER
        exact, partial = [], []
        for key in keys:
            try:
                teams = await self._teams_of(key)
            except HttpError:
                continue
            for t in teams:
                names = [t.get(f, "").lower() for f in ("displayName", "shortDisplayName", "name", "nickname",
                                                       "abbreviation", "location")]
                if q in names:
                    exact.append((key, t))
                elif any(q in n for n in names if n) or (t.get("displayName", "").lower() in q):
                    partial.append((key, t))
        return exact or partial

    async def _latest_event(self, key: str, team: dict) -> tuple[dict, bool] | None:
        """The team's game in progress, else its most recent finished one: (event, finished)."""
        sport, league = LEAGUES[key]
        data = await get_json(f"{ESPN}/{sport}/{league}/teams/{team['id']}/schedule")
        events = (data or {}).get("events", [])
        live = [e for e in events if e["competitions"][0]["status"]["type"].get("state") == "in"]
        if live:
            return live[0], False
        done = [e for e in events if e["competitions"][0]["status"]["type"].get("completed")]
        return (max(done, key=lambda e: e["date"]), True) if done else None

    async def game(self, name: str, league: str = "", tz: ZoneInfo | None = None) -> str:
        matches = await self.find_team(name, league)
        if not matches:
            return f"Couldn't find a team called '{name}'" + (f" in the {league.upper()}." if league else ".")
        # Several teams share a name ("Houston", "Texas"): take the one with the latest game.
        found = []
        for key, team in matches[:4]:
            try:
                ev = await self._latest_event(key, team)
            except HttpError:
                continue
            if ev:
                found.append((ev[0]["date"], key, team, *ev))
        if not found:
            return f"No recent game found for {matches[0][1].get('displayName', name)}."
        _, key, team, event, finished = max(found, key=lambda f: f[0])
        sport, lg = LEAGUES[key]
        summary = await get_json(f"{ESPN}/{sport}/{lg}/summary?event={event['id']}")
        return render_game(summary, event, finished, sport, tz)

    async def scores(self, league: str, day: str = "", tz: ZoneInfo | None = None) -> str:
        key = league.lower()
        if key not in LEAGUES:
            return f"Unknown league '{league}'. Try one of: {', '.join(LEAGUES)}."
        sport, lg = LEAGUES[key]
        tz = tz or ZoneInfo("America/Chicago")
        now = datetime.now(tz)
        when = {"today": now, "yesterday": now - timedelta(days=1), "": None}.get(day.lower())
        if when is None and day:
            try:
                when = datetime.fromisoformat(day)
            except ValueError:
                return "Give the day as today, yesterday or YYYY-MM-DD."
        if when is None:  # by default: today if anything has started, else last night
            data = await get_json(f"{ESPN}/{sport}/{lg}/scoreboard?dates={now:%Y%m%d}")
            if not any(e["competitions"][0]["status"]["type"].get("state") in ("in", "post")
                       for e in (data or {}).get("events", [])):
                when = now - timedelta(days=1)
                data = await get_json(f"{ESPN}/{sport}/{lg}/scoreboard?dates={when:%Y%m%d}")
            else:
                when = now
        else:
            data = await get_json(f"{ESPN}/{sport}/{lg}/scoreboard?dates={when:%Y%m%d}")
        return render_scoreboard(data, f"{key.upper()} on {when:%A %b %d}".replace(" 0", " "), tz)


def _score_line(comp: dict) -> str:
    sides = sorted(comp.get("competitors", []), key=lambda c: c.get("homeAway") != "away")  # away first
    parts = []
    for c in sides:
        s = c.get("score")
        s = s.get("displayValue") if isinstance(s, dict) else s
        parts.append(f"{c.get('team', {}).get('displayName', '?')} {s if s not in (None, '') else ''}".strip())
    status = comp.get("status", {}).get("type", {})
    state = status.get("state")
    tail = "final" if status.get("completed") else (status.get("shortDetail") or status.get("detail") or "")
    winner = next((c.get("team", {}).get("displayName") for c in sides if c.get("winner")), None)
    line = " at ".join(parts) if state == "pre" else " vs ".join(parts)
    return f"{line} ({tail})" + (f"; {winner} won" if winner and status.get("completed") else "")


def render_scoreboard(data: dict, title: str, tz: ZoneInfo) -> str:
    events = (data or {}).get("events", [])
    if not events:
        return f"No {title} games."
    lines = [f"{title}:"]
    for e in events:
        comp = e["competitions"][0]
        line = _score_line(comp)
        if comp.get("status", {}).get("type", {}).get("state") == "pre":
            line += f", starts {_local(e['date'], tz):%I:%M %p}".replace(" 0", " ")
        lines.append("- " + line)
    return "\n".join(lines)


def render_game(summary: dict, event: dict, finished: bool, sport: str, tz: ZoneInfo | None) -> str:
    comp = (summary.get("header", {}).get("competitions") or [event["competitions"][0]])[0]
    when = _local(event["date"], tz or ZoneInfo("America/Chicago"))
    out = [f"{_score_line(comp)}, {when:%a %b %d}".replace(" 0", " ") + ("" if finished else " (in progress)")]
    for team in summary.get("boxscore", {}).get("players", []):
        out.append(f"\n{team.get('team', {}).get('displayName', '?')}:")
        for block in team.get("statistics", []):
            cols = block.get("labels") or block.get("names") or []
            title = block.get("text") or block.get("name") or ""
            athletes = [a for a in block.get("athletes", []) if a.get("stats")]
            if not athletes or not cols:
                continue
            order = [c for c in KEY_COLUMNS.get(sport, []) if c in cols] or cols
            if "PTS" in cols:  # basketball: highest scorers first
                athletes.sort(key=lambda a: -_num(a["stats"][cols.index("PTS")]))
            elif len(athletes) > PER_BLOCK:  # football etc: ESPN lists the leaders first; keep those
                athletes = athletes[:PER_BLOCK]
            if title:
                out.append(f" {title}:")
            for a in athletes:
                stats = dict(zip(cols, a["stats"]))
                out.append(f"  - {a.get('athlete', {}).get('displayName', '?')}: "
                           + ", ".join(f"{c} {stats[c]}" for c in order if c in stats))
    leaders = summary.get("leaders") or []
    if leaders and len(out) == 1:  # no box score (some sports): fall back to the leaders
        for team in leaders:
            for cat in team.get("leaders", []):
                top = (cat.get("leaders") or [{}])[0]
                out.append(f"- {team.get('team', {}).get('displayName', '')} {cat.get('displayName', '')}: "
                           f"{top.get('athlete', {}).get('displayName', '?')} {top.get('displayValue', '')}")
    return "\n".join(out)


def _num(v) -> float:
    try:
        return float(str(v).split("-")[0])
    except ValueError:
        return 0.0


def register_gamestats_tools(registry, settings=None) -> None:
    stats = GameStats()

    def tz():
        name = getattr(settings, "timezone", "") if settings else ""
        try:
            return ZoneInfo(name) if name else None
        except Exception:
            return None

    @registry.register(
        "game_stats",
        "Box score for a team's latest game (or the one in progress): final score and every player's "
        "stats. Use for 'how did the Rockets do', 'who led the Texans in rushing', 'what did Sengun have'. "
        "'league' is optional (nba, nfl, mlb, nhl, college football, college basketball, wnba, mls).",
        {"type": "object", "properties": {"team": {"type": "string"}, "league": {"type": "string"}},
         "required": ["team"]},
    )
    async def game_stats(ctx: ToolContext, team: str, league: str = "") -> str:
        try:
            return await stats.game(team, league, tz())
        except HttpError as exc:
            return f"Couldn't get the stats ({exc}). Say so; don't guess."

    @registry.register(
        "scores",
        "Every game in a league on a day, with scores or start times. Use for 'NBA scores last night', "
        "'any NFL games today'. 'day' is today, yesterday or YYYY-MM-DD; leave it out for today if games "
        "have started, otherwise last night.",
        {"type": "object", "properties": {"league": {"type": "string"}, "day": {"type": "string"}},
         "required": ["league"]},
    )
    async def scores(ctx: ToolContext, league: str, day: str = "") -> str:
        try:
            return await stats.scores(league, day, tz())
        except HttpError as exc:
            return f"Couldn't get the scores ({exc}). Say so; don't guess."
