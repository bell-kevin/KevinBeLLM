# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sports scores and schedules from open sources that need no key and no account.

SportScore answers for basketball and soccer, games being played included. It is free for
open-source apps that show a "Powered by SportScore" link, so its source line always says
that. The NFL comes from nflverse, and college football and baseball from SportsDataverse:
tables under CC BY 4.0, which hold no score of a game that is still being played. No open
source of NHL results was found, so there is none here.
"""

from __future__ import annotations

import asyncio
import csv
import io
import re
import time
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from .upstream import get_file, get_json


SPORTSCORE = "https://sportscore.com"
NFL_TABLE = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv"
SPORTS_TABLES = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
MAX_TABLE_BYTES = 24 * 1024 * 1024
TABLE_KEPT_SECONDS = 300
MAX_GAMES = 40
LAST_GAMES = 3
NEXT_GAMES = 2
MAX_TEAMS_TRIED = 4
EASTERN = ZoneInfo("America/New_York")

FINAL = "final"
PLAYING = "being played now"
TO_COME = "not started yet"
NO_SCORE_YET = "started, but this source has no score yet"
UNNAMED = "an opponent that this source does not name yet"


@dataclass(frozen=True)
class League:
    name: str
    sport: str = ""
    competitions: tuple[str, ...] = ()
    # What SportScore puts after the names of the teams.
    suffix: str = ""


LEAGUES = {
    "nfl": League("NFL"),
    "college_football": League("college football"),
    "mlb": League("MLB"),
    "nba": League("NBA", "basketball", ("national-basketball-association", "nba")),
    "wnba": League("WNBA", "basketball", ("womens-national-basketball-association",)),
    "mens_college_basketball": League(
        "men's college basketball",
        "basketball",
        ("national-collegiate-athletic-association", "ncaa-division-i-mens-basketball"),
    ),
    "womens_college_basketball": League(
        "women's college basketball",
        "basketball",
        ("womens-national-collegiate-athletic-association",),
        " women",
    ),
    "mls": League("MLS", "football", ("united-states-major-league-soccer",)),
    "nwsl": League("NWSL", "football", ("united-states-womens-national-soccer-league",)),
    "premier_league": League("Premier League", "football", ("english-premier-league",)),
    "champions_league": League("Champions League", "football", ("uefa-champions-league",)),
    "la_liga": League("La Liga", "football", ("spanish-la-liga",)),
    "bundesliga": League("Bundesliga", "football", ("bundesliga",)),
    "serie_a": League("Serie A", "football", ("italian-serie-a",)),
    "ligue_1": League("Ligue 1", "football", ("french-ligue-1",)),
    "liga_mx": League("Liga MX", "football", ("mexico-liga-mx",)),
    "soccer": League("soccer", "football"),
}


@dataclass
class Game:
    """One game. ``day`` is the only thing known about when some of them were played."""

    home: str
    away: str
    status: str
    starts: datetime | None = None
    day: date | None = None
    home_score: int | None = None
    away_score: int | None = None
    details: dict[str, str] = field(default_factory=dict)
    neutral: bool = False

    def on(self, zone: tzinfo) -> date | None:
        return self.starts.astimezone(zone).date() if self.starts else self.day

    def shown(self) -> dict[str, Any]:
        between = "against" if self.neutral else "at"
        shown: dict[str, Any] = {
            "game": f"{self.away} {between} {self.home}",
            "status": self.status,
        }
        if self.home_score is not None and self.away_score is not None:
            sides = [(self.home_score, self.home), (self.away_score, self.away)]
            sides.sort(key=lambda side: -side[0])
            shown["score"] = ", ".join(f"{name} {points}" for points, name in sides)
            if self.status == FINAL:
                tied = self.home_score == self.away_score
                shown["winner"] = "nobody, it was a tie" if tied else sides[0][1]
        shown |= self.details
        if self.starts:
            shown["starts_at"] = self.starts.astimezone(UTC).isoformat()
        elif self.day:
            shown["day"] = self.day.isoformat()
            if self.status == TO_COME:
                shown["start_time"] = "not set yet in this source"
        return shown


def _spoken(day: date) -> str:
    return f"{day:%A}, {day:%B} {day.day}, {day.year}"


def _text(value: Any) -> str:
    return " ".join(value.split())[:120] if isinstance(value, str) else ""


def _points(value: Any) -> int | None:
    """Scores come as 21, "21" and "21.0"."""
    match = re.fullmatch(r"(\d{1,3})(?:\.0)?", str(value).strip()) if value is not None else None
    return int(match[1]) if match else None


def _words(name: str) -> list[str]:
    """ "Weber State" and "Weber St." are the same words here."""
    plain = re.sub(r"[^a-z0-9 ]", " ", name.casefold().replace("'", "").replace("\u2019", ""))
    return ["state" if word == "st" else word for word in plain.split() if word != "the"]


# How the table of college teams shortens states, and what people call some teams.
_SHORT_STATES = {
    "ala": "alabama", "ariz": "arizona", "ark": "arkansas", "colo": "colorado",
    "conn": "connecticut", "fl": "florida", "fla": "florida", "ga": "georgia",
    "ill": "illinois",
    "ind": "indiana", "ky": "kentucky", "la": "louisiana", "mich": "michigan",
    "miss": "mississippi", "mo": "missouri", "ohio": "oh", "tenn": "tennessee",
    "wash": "washington",
}  # fmt: skip
_ALSO_CALLED = {
    "appalachian state": "app state",
    "army": "army west point",
    "connecticut": "uconn",
    "miami": "miami florida",
    "miami florida": "miami florida",
    "miami oh": "miami oh",
    "miami redhawks": "miami oh",
    "mississippi": "ole mississippi",
    "mississippi state": "mississippi state",
    "mississippi valley": "mississippi valley",
    "pitt": "pittsburgh",
    "unc": "north carolina",
    "usc": "southern california",
}
_NICKNAMES = {"bucs": "buccaneers", "dbacks": "diamondbacks", "niners": "49ers", "pats": "patriots"}


def _college_words(name: str) -> list[str]:
    return [_SHORT_STATES.get(word, word) for word in _words(name)]


def _team_in(names: Iterable[str], asked: str, college: bool) -> str:
    """The team that is meant: "Utah State Aggies" is "Utah St.", and not "Utah"."""
    split = _college_words if college else _words
    words = split(asked)
    if college:
        for name in sorted(_ALSO_CALLED, key=len, reverse=True):
            if f"{' '.join(words)} ".startswith(f"{name} "):
                words = _ALSO_CALLED[name].split() + words[len(name.split()) :]
                break
    else:
        words = [_NICKNAMES.get(word, word) for word in words]
    named = {name: split(name) for name in sorted(set(names)) if name}
    whole = [name for name, own in named.items() if set(own) <= set(words)]
    if whole:
        return max(whole, key=lambda name: len(named[name]))
    part = [name for name, own in named.items() if set(words) <= set(own)]
    if not part and not college:
        # "LA Rams" and "the Niners" name a team by its last word.
        part = [name for name, own in named.items() if own[-1:] and own[-1] in words]
    if len(part) == 1:
        return part[0]
    if part:
        raise HTTPException(
            status_code=404, detail=f"Several teams fit {asked}: {', '.join(part[:8])}. Say which"
        )
    raise HTTPException(status_code=404, detail=f"No team called {asked} was found there")


# ---------- Tables: the NFL, college football and baseball ----------

_kept_tables: dict[str, tuple[float, list[dict[str, str]], str | None]] = {}


async def _table(
    client: httpx.AsyncClient, url: str, table: Table, today: date
) -> tuple[list[dict[str, str]], str | None]:
    """The rows of a published table since last year, and when it was last updated."""
    kept = _kept_tables.get(url)
    if kept and time.monotonic() - kept[0] < TABLE_KEPT_SECONDS:
        return kept[1], kept[2]
    body, updated = await get_file(client, url, provider=table.provider)
    rows = await asyncio.to_thread(_read_table, body, table, str(today.year - 1))
    _kept_tables.clear()
    _kept_tables[url] = (time.monotonic(), rows, updated)
    return rows, updated


def _read_table(body: bytes, table: Table, since: str) -> list[dict[str, str]]:
    try:
        if body[:2] == b"\x1f\x8b":
            unpack = zlib.decompressobj(zlib.MAX_WBITS | 16)
            body = unpack.decompress(body, MAX_TABLE_BYTES)
            if unpack.unconsumed_tail:
                raise ValueError("the table is too large")
        rows = csv.DictReader(io.StringIO(body.decode("utf-8", errors="replace")))
        return [
            {name: row.get(name) or "" for name in table.columns}
            for row in rows
            if (row.get("season") or since) >= since
        ]
    except (zlib.error, csv.Error, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail=f"{table.provider} returned data that could not be read"
        ) from exc


_NFL_TEAMS = {
    "ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens",
    "BUF": "Buffalo Bills", "CAR": "Carolina Panthers", "CHI": "Chicago Bears",
    "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns", "DAL": "Dallas Cowboys",
    "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
    "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAX": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs", "LA": "Los Angeles Rams", "LAC": "Los Angeles Chargers",
    "LV": "Las Vegas Raiders", "MIA": "Miami Dolphins", "MIN": "Minnesota Vikings",
    "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants",
    "NYJ": "New York Jets", "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers",
    "SEA": "Seattle Seahawks", "SF": "San Francisco 49ers", "TB": "Tampa Bay Buccaneers",
    "TEN": "Tennessee Titans", "WAS": "Washington Commanders",
}  # fmt: skip
_NFL_ROUNDS = {
    "WC": "Wild Card round", "DIV": "Divisional round", "CON": "Conference championship",
    "SB": "Super Bowl",
}  # fmt: skip


def _state(starts: datetime | None, has_score: bool, now: datetime) -> str:
    """For a table whose scores come when a game is over."""
    if has_score:
        return FINAL
    return NO_SCORE_YET if starts and starts <= now else TO_COME


Rows = list[dict[str, str]]


def _nfl_games(rows: Rows, now: datetime) -> list[Game | None]:
    return [_nfl_game(row, now) for row in rows]


def _nfl_game(row: dict[str, str], now: datetime) -> Game | None:
    try:
        day = date.fromisoformat(row["gameday"])
        clock = row.get("gametime") or ""
        starts = (
            datetime.combine(day, datetime.strptime(clock, "%H:%M").time(), EASTERN)
            if clock
            else None
        )
        home, away = (_NFL_TEAMS.get(row[side], row[side]) for side in ("home_team", "away_team"))
    except (KeyError, ValueError):
        return None
    scores = _points(row.get("home_score")), _points(row.get("away_score"))
    kind = row.get("game_type") or "REG"
    return Game(
        home, away, _state(starts, None not in scores, now), starts, day, *scores,
        {"round": _NFL_ROUNDS.get(kind) or f"week {row.get('week')}"},
        row.get("location") == "Neutral",
    )  # fmt: skip


_RECORD = re.compile(r"\s*\(\d+-\d+(?:-\d+)?\).*$")
_OPPONENT = re.compile(
    r"(?P<away>@ )?(?:#\d+ )?(?P<name>.+?)(?: @(?P<site>[^()]+?))?"
    r"(?: \((?P<event>20\d\d.+|[^()]*Bowl[^()]*)\)| (?P<title>20\d\d.+))?"
)
_NOT_NAMED = ("TBA", "TBD")


def _college_games(rows: Rows, now: datetime) -> list[Game | None]:
    """Most games stand in the table twice, once for each team.

    A team is "Kansas Jayhawks" in its own rows and "Kansas" in those of its opponents. The
    short name counts everywhere, so that the two become one game.
    """
    facing: dict[tuple[str, str], str] = {}
    for row in rows:
        if match := _OPPONENT.fullmatch(_text(row.get("opponent"))):
            facing[(row["date"][:10], match["name"])] = _college_name(row)
    short: dict[str, str] = {}
    for (day, opponent), team in facing.items():
        words = team.split()
        for end in range(len(words), 0, -1):
            name = " ".join(words[:end])
            if f"{facing.get((day, name), '')} ".startswith(f"{opponent} "):
                short[team] = name
                break
    games = [game for row in rows if (game := _college_game(row, now, short))]
    # The other team's row can name both sides of a game before this team's row does.
    named = {
        (game.day, side)
        for game in games
        if UNNAMED not in (game.home, game.away)
        for side in (game.home, game.away)
    }
    return [
        game
        for game in games
        if UNNAMED not in (game.home, game.away)
        or not named & {(game.day, game.home), (game.day, game.away)}
    ]


def _college_name(row: dict[str, str]) -> str:
    return _RECORD.sub("", _text(row.get("team_name")))


def _college_game(row: dict[str, str], now: datetime, short: dict[str, str]) -> Game | None:
    match = _OPPONENT.fullmatch(_text(row.get("opponent")))
    team = _college_name(row)
    team = short.get(team, team)
    written = _text(row.get("date"))
    if not match or not team:
        return None
    try:
        day = datetime.strptime(written[:10], "%m/%d/%Y").date()
        starts = (
            datetime.strptime(written, "%m/%d/%Y %I:%M %p").replace(tzinfo=EASTERN)
            if len(written) > 10
            else None
        )
    except ValueError:
        return None
    own, other = _points(row.get("team_score")), _points(row.get("opponent_score"))
    status = _state(starts, own is not None and other is not None, now)
    if status == TO_COME and not starts and day < now.astimezone(EASTERN).date():
        status = NO_SCORE_YET
    opponent = match["name"].strip()
    if opponent in _NOT_NAMED:
        opponent = UNNAMED
    details = {}
    if event := match["event"] or match["title"]:
        details["event"] = event
    elif (day.month, day.day) >= (12, 14) or day.month == 1:
        # Bowls start after Army and Navy have played, on the second Saturday of December.
        details["event"] = "a bowl game, which this source does not name"
    if match["site"]:
        details["place"] = match["site"]
    home, away = (opponent, team) if match["away"] else (team, opponent)
    scores = (other, own) if match["away"] else (own, other)
    return Game(home, away, status, starts, day, *scores, details, bool(match["site"]))


_BASEBALL_KINDS = {
    "S": "spring training", "F": "Wild Card series", "D": "Division Series",
    "L": "League Championship Series", "W": "World Series", "A": "All-Star Game",
}  # fmt: skip


def _baseball_games(rows: Rows, now: datetime) -> list[Game | None]:
    return [_baseball_game(row, now) for row in rows]


def _baseball_game(row: dict[str, str], now: datetime) -> Game | None:
    try:
        starts = datetime.fromisoformat(row["game_datetime"].replace("Z", "+00:00"))
        home, away = _text(row["home_team_name"]), _text(row["away_team_name"])
    except (KeyError, ValueError):
        return None
    starts = starts if starts.tzinfo else starts.replace(tzinfo=UTC)
    state = _text(row.get("detailed_state"))
    scores = _points(row.get("home_score")), _points(row.get("away_score"))
    if state.startswith(("Final", "Completed", "Game Over")):
        status = FINAL
    elif state.startswith(("Postponed", "Cancelled", "Suspended")):
        status, scores = state.casefold(), (None, None)
    else:
        status, scores = _state(starts, False, now), (None, None)
    kind = _BASEBALL_KINDS.get(row.get("game_type") or "")
    return Game(home, away, status, starts, None, *scores, {"round": kind} if kind else {})


@dataclass(frozen=True)
class Table:
    urls: Callable[[date], list[str]]
    read: Callable[[Rows, datetime], list[Game | None]]
    columns: tuple[str, ...]
    provider: str
    page: str
    note: str


def _college_season(today: date) -> list[str]:
    season = today.year if today.month >= 7 else today.year - 1
    name = "ncaa_mfb_schedule"
    return [f"{SPORTS_TABLES}/{name}/{name}_{year}.csv.gz" for year in (season, season - 1)]


def _baseball_season(today: date) -> list[str]:
    return [
        f"{SPORTS_TABLES}/mlb_schedules/mlb_schedule_{year}.csv.gz"
        for year in (today.year, today.year - 1)
    ]


_ONCE_A_DAY = (
    "This source gets new scores about once a day and has none of a game being played. For a "
    "game that has started, web_search may have the score."
)
TABLES = {
    "nfl": Table(
        lambda _today: [NFL_TABLE],
        _nfl_games,
        (
            "gameday", "gametime", "home_team", "away_team", "home_score", "away_score",
            "game_type", "week", "location",
        ),
        "nflverse (CC BY 4.0)",
        "https://github.com/nflverse/nflverse-data/releases/tag/schedules",
        "This source has a score once a game is over, and none of a game being played.",
    ),
    "college_football": Table(
        _college_season,
        _college_games,
        ("team_name", "date", "opponent", "team_score", "opponent_score"),
        "SportsDataverse (CC BY 4.0)",
        "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/ncaa_mfb_schedule",
        f"{_ONCE_A_DAY} It does not name bowls: web_search does.",
    ),
    "mlb": Table(
        _baseball_season,
        _baseball_games,
        (
            "game_datetime", "home_team_name", "away_team_name", "home_score", "away_score",
            "detailed_state", "game_type",
        ),
        "SportsDataverse (CC BY 4.0)",
        "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/mlb_schedules",
        _ONCE_A_DAY,
    ),
}


def _once_each(games: Iterable[Game | None]) -> list[Game]:
    found: dict[tuple[Any, ...], Game] = {}
    for game in games:
        if game:
            found.setdefault((game.day, game.starts, *sorted((game.home, game.away))), game)
    return list(found.values())


async def _from_table(
    client: httpx.AsyncClient, league: str, team: str | None, wanted: Wanted
) -> tuple[list[Game], str | None, dict[str, Any]]:
    table = TABLES[league]
    rows: Rows = []
    updated: str | None = None
    for url in table.urls(wanted.today):
        try:
            rows, updated = await _table(client, url, table, wanted.today)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        # Before a season its table can be missing or empty, so the last season answers.
        if rows:
            break
    games = _once_each(table.read(rows, wanted.now))
    if team:
        sides = (side for game in games for side in (game.home, game.away))
        name = _team_in(sides, team, college=league == "college_football")
        games = [game for game in games if name in (game.home, game.away)]
        team = name
    extra: dict[str, Any] = {"about_this_source": table.note}
    if updated:
        extra["updated_at"] = updated
    name = LEAGUES[league].name
    extra["sources"] = [
        {"name": f"{name[0].upper()}{name[1:]} scores from {table.provider}", "url": table.page}
    ]
    return games, team, extra


# ---------- SportScore: basketball and soccer ----------


def _sportscore_game(match: Any, of_any_league: bool = False) -> Game | None:
    if not isinstance(match, dict) or not _text(match.get("home")) or not _text(match.get("away")):
        return None
    try:
        starts = datetime.fromisoformat(str(match.get("time")).replace("Z", "+00:00"))
    except ValueError:
        return None
    starts = starts if starts.tzinfo else starts.replace(tzinfo=UTC)
    said = _text(match.get("status")).casefold()
    day = None
    if said == "upcoming" and (day := _day_without_time(starts, match)):
        starts = None
    scores = _points(match.get("home_score")), _points(match.get("away_score"))
    status = {"finished": FINAL, "live": PLAYING, "upcoming": TO_COME}.get(
        said, _text(match.get("status_text")).casefold() or said or "unknown"
    )
    if status not in (FINAL, PLAYING):
        scores = (None, None)
    details = {}
    shoot_out = _points(match.get("home_shootout_score")), _points(match.get("away_shootout_score"))
    if status == FINAL and None not in shoot_out and shoot_out[0] != shoot_out[1]:
        sides = sorted(zip(shoot_out, (match["home"], match["away"]), strict=True), reverse=True)
        details["winner"] = f"{_text(sides[0][1])}, {sides[0][0]} to {sides[1][0]} on penalties"
    if status == PLAYING and _text(match.get("status_text")):
        details["part_of_the_game"] = _text(match.get("status_text"))
    if of_any_league and _text(match.get("competition")):
        details["competition"] = _text(match.get("competition"))
    return Game(
        _text(match["home"]), _text(match["away"]), status, starts, day, *scores, details
    )  # fmt: skip


_AMERICAN = tuple(
    ZoneInfo(f"America/{city}")
    for city in ("New_York", "Chicago", "Denver", "Phoenix", "Los_Angeles")
)
_AMERICAN_LEAGUES = frozenset(
    slug
    for league in ("nba", "wnba", "mens_college_basketball", "womens_college_basketball")
    for slug in LEAGUES[league].competitions
)


def _day_without_time(starts: datetime, match: dict[str, Any]) -> date | None:
    """An American game whose time is not set yet stands at midnight where it is played."""
    if match.get("competition_slug") not in _AMERICAN_LEAGUES or "Hawai" in match["home"]:
        return None
    for zone in _AMERICAN:
        there = starts.astimezone(zone)
        if (there.hour, there.minute) == (0, 0):
            return there.date()
    return None


async def _sportscore(client: httpx.AsyncClient, path: str, **params: Any) -> dict[str, Any]:
    payload = await get_json(client, f"{SPORTSCORE}{path}", params, provider="SportScore")
    return payload if isinstance(payload, dict) else {}


def _listed(payload: dict[str, Any], name: str) -> list[dict[str, Any]]:
    value = payload.get(name)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


async def _league_games(
    client: httpx.AsyncClient, league: League, wanted: Wanted
) -> list[Game]:
    """A day here lies in two days of UTC, which is how SportScore counts them."""
    first = datetime.combine(wanted.first, datetime.min.time(), wanted.zone).astimezone(UTC)
    after = datetime.combine(
        wanted.last + timedelta(days=1), datetime.min.time(), wanted.zone
    ).astimezone(UTC) - timedelta(seconds=1)
    count = (after.date() - first.date()).days + 1
    days = [first.date() + timedelta(days=step) for step in range(count)]
    answers = await asyncio.gather(
        *(
            _sportscore(
                client, "/api/v1/fixtures/", sport=league.sport,
                competition=league.competitions[0], date=day.isoformat(), limit=200,
            )
            for day in days
        )
    )  # fmt: skip
    return _once_each(
        _sportscore_game(match) for answer in answers for match in _listed(answer, "matches")
    )


# "Utah" is the Utes and neither Utah State nor Utah Valley.
_OTHER_SCHOOL = frozenset(
    "state tech valley southern northern eastern western central north south east west women u21 "
    "u20 u19 u18 b ii reserves tech international a m".split()
)


def _how_near(name: str, asked: str) -> tuple[int, int, int]:
    own, words = _words(name), _words(asked)
    extra = set(own) - set(words)
    return len(set(words) - set(own)), len(extra & _OTHER_SCHOOL), len(extra)


async def _team_games(
    client: httpx.AsyncClient, league: League, asked: str
) -> tuple[list[Game], str]:
    words = asked if league.suffix.strip() in asked.casefold() else asked + league.suffix
    found = await _sportscore(client, "/api/v1/search/", q=words, sport=league.sport, limit=20)
    teams = [
        team for team in _listed(found, "teams") if team.get("slug") and _text(team.get("name"))
    ]
    teams.sort(key=lambda team: _how_near(_text(team["name"]), words))
    for team in teams[:MAX_TEAMS_TRIED]:
        answer = await _sportscore(
            client, "/api/widget/team/", sport=league.sport, slug=str(team["slug"])[:120], limit=50
        )
        matches = _listed(answer, "matches")
        if league.competitions and not any(
            match.get("competition_slug") in league.competitions for match in matches
        ):
            continue
        if games := _once_each(_sportscore_game(match, True) for match in matches):
            return games, _text(team["name"])
    raise HTTPException(
        status_code=404, detail=f"No {league.name} team called {asked} was found with any games"
    )


# ---------- What was asked ----------


@dataclass(frozen=True)
class Wanted:
    now: datetime
    zone: tzinfo
    day: date | None

    @property
    def today(self) -> date:
        return self.now.astimezone(self.zone).date()

    @property
    def first(self) -> date:
        return self.day or self.today - timedelta(days=1)

    @property
    def last(self) -> date:
        return self.day or self.today

    def in_words(self) -> str:
        if self.day:
            return f"on {_spoken(self.day)}"
        return f"on {_spoken(self.first)} or {_spoken(self.last)}"


def _in_order(games: list[Game], zone: tzinfo) -> list[Game]:
    def when(game: Game) -> tuple[date, datetime]:
        day = game.on(zone) or date.min
        return day, game.starts or datetime.combine(day, datetime.max.time(), UTC)

    return sorted(games, key=when)


def _around(games: list[Game], wanted: Wanted) -> tuple[list[Game], list[Game]]:
    """The games of the last day before the wanted one, and those of the next after it."""
    days = sorted({day for game in games if (day := game.on(wanted.zone))})
    before = [day for day in days if day < wanted.first]
    after = [day for day in days if day > wanted.last]
    return (
        [game for game in games if before and game.on(wanted.zone) == before[-1]],
        [game for game in games if after and game.on(wanted.zone) == after[0]],
    )


async def scores(
    client: httpx.AsyncClient,
    league: str,
    team: str | None,
    day: date | None,
    time_zone: str | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """A league's games of a day, or of yesterday and today, or a team's last and next games."""
    try:
        zone: tzinfo = ZoneInfo(time_zone) if time_zone else UTC
    except (KeyError, ValueError, OSError):
        zone = UTC
    wanted = Wanted(now or datetime.now(UTC), zone, day)
    about = LEAGUES[league]
    whole_season = league in TABLES or team is not None
    if league in TABLES:
        games, team, extra = await _from_table(client, league, team, wanted)
    else:
        if team:
            games, team = await _team_games(client, about, team)
        elif about.competitions:
            games = await _league_games(client, about, wanted)
        else:
            raise HTTPException(status_code=422, detail="Name a soccer team, or a soccer league")
        extra = {"sources": [{"name": "Powered by SportScore", "url": f"{SPORTSCORE}/"}]}
    games = _in_order(games, zone)
    result: dict[str, Any] = {"league": about.name}
    if team:
        result["team"] = team
    if team and not day:
        over = [game for game in games if game.status == FINAL]
        playing = [game for game in games if game.status in (PLAYING, NO_SCORE_YET)]
        coming = [game for game in games if game.status == TO_COME]
        shown = _in_order(over[-LAST_GAMES:] + playing[-2:] + coming[:NEXT_GAMES], zone)
        if not playing:
            result["note"] = f"No game of {team} is being played right now."
        if not shown:
            result["note"] = f"No games of {team} are listed."
    else:
        shown = [
            game for game in games if (on := game.on(zone)) and wanted.first <= on <= wanted.last
        ]
        who = f"{team} games" if team else f"{about.name} games"
        if not shown:
            result["note"] = f"There were or are no {who} {wanted.in_words()}. Say so."
            if whole_season:
                before, after = _around(games, wanted)
                result["last_games_before"] = [game.shown() for game in before[:MAX_GAMES]]
                result["next_games_after"] = [game.shown() for game in after[:NEXT_GAMES]]
        elif len(shown) > MAX_GAMES:
            result["note"] = (
                f"{len(shown)} {who} were found and {MAX_GAMES} are listed. Ask with a team for "
                "any other."
            )
            shown = _most_wanted(shown)
    result["games"] = [game.shown() for game in shown]
    return result | extra


def _most_wanted(games: list[Game]) -> list[Game]:
    """Of too many games, those being played and those that are over, the latest of them."""
    rank = {PLAYING: 0, FINAL: 1}
    chosen = sorted(range(len(games)), key=lambda at: (rank.get(games[at].status, 2), -at))
    return [games[at] for at in sorted(chosen[:MAX_GAMES])]
