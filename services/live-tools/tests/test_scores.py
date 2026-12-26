# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scores against recorded shapes of their sources, on a fixed day: December 26, 2026."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app import scores, upstream


# 2:30 PM in Denver.
NOW = datetime(2026, 12, 26, 21, 30, tzinfo=UTC)
DENVER = "America/Denver"
Provider = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _nothing_kept(monkeypatch) -> None:
    scores._kept_tables.clear()
    monkeypatch.setattr(upstream, "RETRY_DELAY_SECONDS", 0)


def _scores(
    provider: Provider, league: str, team: str | None = None, day: date | None = None
) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await scores.scores(client, league, team, day, DENVER, NOW)

    return asyncio.run(run())


def _found(result: dict[str, Any]) -> list[tuple[str, str]]:
    return [(game["game"], game.get("score", game["status"])) for game in result["games"]]


# ---------- Tables ----------

NFL = """season,game_type,week,gameday,gametime,away_team,away_score,home_team,home_score,location
2024,REG,1,2024-09-05,20:20,BAL,20,KC,27,Home
2026,REG,15,2026-12-21,20:15,LV,10,DEN,24,Home
2026,REG,16,2026-12-25,13:00,DAL,21.0,WAS,21.0,Home
2026,REG,16,2026-12-25,20:15,DEN,17,KC,20,Home
2026,REG,16,2026-12-26,13:00,GB,,CHI,,Home
2026,REG,16,2026-12-27,16:25,LA,,SF,,Neutral
2026,REG,17,2027-01-03,16:25,DEN,,LAC,,Home
"""
COLLEGE = """season,team_name,date,opponent,result,team_score,opponent_score
2026,Texas A&M Aggies (11-1),09/05/2026,North Dakota St.,W 50-0,50,0
2026,North Dakota St. Bison (4-8) *First season,09/05/2026,@ Texas A&M,L 0-50,0,50
2026,Utah Utes (11-1),11/28/2026,Kansas,W 31-20,31,20
2026,Kansas Jayhawks (5-7),11/28/2026,@ #12 Utah,L 20-31,20,31
2026,Utah St. Aggies (6-6),11/28/2026,Boise St.,L 20-31,20,31
2026,Boise St. Broncos (9-4),11/28/2026,@ Utah St.,W 31-20,31,20
2026,Hawaii Rainbow Warriors (8-5),12/24/2026,"#25 California @Honolulu, HI (Hawaii Bowl)",W 35-31,35,31
2026,California Golden Bears (7-6),12/24/2026,"Hawaii @Honolulu, HI (Hawaii Bowl)",L 31-35,31,35
2026,Clemson Tigers (8-4),12/26/2026 12:00 PM,"Pittsburgh @Bronx, NY (Pinstripe Bowl)",,,
2026,Pittsburgh Panthers (8-4),12/26/2026 12:00 PM,"Clemson @Bronx, NY (Pinstripe Bowl)",,,
2026,Utah Utes (11-1),12/31/2026 07:30 PM,"#10 Miami (FL) @Glendale, AZ (Fiesta Bowl)",,,
2026,Miami (FL) Hurricanes (10-2),12/31/2026 07:30 PM,"#2 Utah @Glendale, AZ (Fiesta Bowl)",,,
2026,Miami (OH) RedHawks (7-5),11/28/2026,Ohio,L 3-6,3,6
2026,Ohio Bobcats (7-5),11/28/2026,@ Miami (OH),W 6-3,6,3
2026,Southern California Trojans (9-3),11/28/2026,TBA,,,
2026,Texas Tech Red Raiders (11-2),12/19/2026,@ #3 Oregon 2026-27 College Football Playoff,L 6-9,6,9
2026,Oregon Ducks (12-1),12/19/2026,#9 Texas Tech 2026-27 College Football Playoff,W 9-6,9,6
2026,Oregon Ducks (12-1),12/30/2026 07:30 PM,"TBA @Miami, FL (2026-27 College Football Playoff)",,,
2026,Texas Longhorns (12-1),12/30/2026 07:30 PM,"#3 Oregon @Miami, FL (2026-27 College Football Playoff)",,,
2026,Minnesota Golden Gophers (7-5),12/27/2026 08:00 PM,"UCF @Tempe, AZ",,,
2026,Northern Ariz. Lumberjacks (5-7),11/21/2026,@ Mississippi St.,L 3-6,3,6
2026,Mississippi St. Bulldogs (5-7),11/21/2026,Northern Ariz.,W 6-3,6,3
2026,Kentucky Wildcats (5-7),11/21/2026,Tennessee Tech,W 6-3,6,3
2026,Tennessee Tech Golden Eagles (5-7),11/21/2026,@ Kentucky,L 3-6,3,6
2026,Morehead St. Eagles (5-7),11/21/2026,Kentucky St.,W 6-3,6,3
"""


def _files(request: httpx.Request) -> httpx.Response:
    if request.url.host == "github.com":
        if request.url.path.endswith("mlb_schedule_2026.csv.gz"):
            return httpx.Response(404)
        address = f"https://release-assets.githubusercontent.com{request.url.path}?signature=1"
        return httpx.Response(302, headers={"Location": address})
    assert request.url.host == "release-assets.githubusercontent.com"
    path = request.url.path
    body = NFL.encode() if path.endswith("games.csv") else gzip.compress(COLLEGE.encode())
    when = {"Last-Modified": "Sat, 26 Dec 2026 16:40:00 GMT"}
    return httpx.Response(200, content=body, headers=when)


def test_last_nights_nfl_games() -> None:
    result = _scores(_files, "nfl", day=date(2026, 12, 25))
    assert _found(result) == [
        ("Dallas Cowboys at Washington Commanders", "Washington Commanders 21, Dallas Cowboys 21"),
        ("Denver Broncos at Kansas City Chiefs", "Kansas City Chiefs 20, Denver Broncos 17"),
    ]
    assert result["games"][0]["winner"] == "nobody, it was a tie"
    assert result["games"][1] == {
        "game": "Denver Broncos at Kansas City Chiefs",
        "status": "final",
        "score": "Kansas City Chiefs 20, Denver Broncos 17",
        "winner": "Kansas City Chiefs",
        "round": "week 16",
        "starts_at": "2026-12-26T01:15:00+00:00",
    }
    assert result["updated_at"] == "2026-12-26T16:40:00+00:00"
    assert "nflverse" in result["sources"][0]["name"]


def test_a_game_that_has_started_is_neither_over_nor_to_come() -> None:
    result = _scores(_files, "nfl", day=date(2026, 12, 26))
    assert _found(result) == [("Green Bay Packers at Chicago Bears", scores.NO_SCORE_YET)]
    assert "winner" not in result["games"][0]


def test_a_day_without_games_says_so_and_names_the_nearest() -> None:
    result = _scores(_files, "nfl", day=date(2026, 12, 23))
    assert result["games"] == []
    assert "no NFL games on Wednesday, December 23, 2026" in result["note"]
    assert [game["game"] for game in result["last_games_before"]] == [
        "Las Vegas Raiders at Denver Broncos"
    ]
    assert result["next_games_after"][0]["game"] == "Dallas Cowboys at Washington Commanders"


def test_a_teams_last_and_next_games() -> None:
    result = _scores(_files, "nfl", "Broncos")
    assert result["team"] == "Denver Broncos"
    assert _found(result) == [
        ("Las Vegas Raiders at Denver Broncos", "Denver Broncos 24, Las Vegas Raiders 10"),
        ("Denver Broncos at Kansas City Chiefs", "Kansas City Chiefs 20, Denver Broncos 17"),
        ("Denver Broncos at Los Angeles Chargers", "not started yet"),
    ]


def test_college_games_are_listed_once() -> None:
    result = _scores(_files, "college_football")
    assert _found(result) == [("Pittsburgh against Clemson", scores.NO_SCORE_YET)]
    assert result["games"][0]["event"] == "Pinstripe Bowl"
    assert result["games"][0]["place"] == "Bronx, NY"
    assert "web_search" in result["about_this_source"]


@pytest.mark.parametrize(
    ("asked", "team"),
    [
        ("Utah Utes", "Utah"),
        ("Utah State Aggies", "Utah St."),
        ("Texas A&M", "Texas A&M"),
        ("Miami Hurricanes", "Miami (FL)"),
        ("miami (ohio)", "Miami (OH)"),
        ("North Dakota State", "North Dakota St."),
        ("California", "California"),
        ("USC Trojans", "Southern California Trojans"),
        ("Kentucky", "Kentucky"),
        ("Kentucky State", "Kentucky St."),
        ("Northern Arizona", "Northern Ariz."),
        ("Mississippi State", "Mississippi St."),
    ],
)
def test_which_college_team_is_meant(asked: str, team: str) -> None:
    assert _scores(_files, "college_football", asked)["team"] == team


def test_a_playoff_game_is_known_by_both_teams() -> None:
    result = _scores(_files, "college_football", "Oregon Ducks")
    assert _found(result) == [
        ("Texas Tech at Oregon", "Oregon 9, Texas Tech 6"),
        ("Oregon against Texas Longhorns", "not started yet"),
    ]
    assert result["games"][0]["event"] == "2026-27 College Football Playoff"


def test_a_bowl_without_a_name_is_still_a_bowl() -> None:
    result = _scores(_files, "college_football", day=date(2026, 12, 27))
    assert _found(result) == [("UCF against Minnesota Golden Gophers", "not started yet")]
    assert result["games"][0]["event"].startswith("a bowl game")
    assert "does not name bowls" in result["about_this_source"]


def test_a_college_team_with_a_bowl_ahead() -> None:
    result = _scores(_files, "college_football", "Utah")
    assert _found(result) == [
        ("Kansas at Utah", "Utah 31, Kansas 20"),
        ("Miami (FL) against Utah", "not started yet"),
    ]
    assert result["games"][0]["day"] == "2026-11-28"
    assert result["games"][1]["starts_at"] == "2027-01-01T00:30:00+00:00"


@pytest.mark.parametrize(
    ("asked", "team"),
    [
        ("LA Rams", "Los Angeles Rams"),
        ("the Niners", "San Francisco 49ers"),
        ("Kansas City", "Kansas City Chiefs"),
    ],
)
def test_which_nfl_team_is_meant(asked: str, team: str) -> None:
    assert _scores(_files, "nfl", asked)["team"] == team


@pytest.mark.parametrize("asked", ["Alabama", "Narnia Lions"])
def test_a_team_that_is_not_there(asked: str) -> None:
    with pytest.raises(HTTPException) as missing:
        _scores(_files, "college_football", asked)
    assert missing.value.status_code == 404
    assert asked in missing.value.detail


def test_baseball_before_its_table_is_there() -> None:
    rows = (
        "season,game_datetime,detailed_state,game_type,home_team_name,away_team_name,home_score,"
        "away_score\n"
        "2025,2025-10-31T00:08:00Z,Final,W,Toronto Blue Jays,Los Angeles Dodgers,4,5\n"
        "2025,2025-09-01T00:08:00Z,Postponed,R,Colorado Rockies,Los Angeles Dodgers,,\n"
    )

    def provider(request: httpx.Request) -> httpx.Response:
        if "2026" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=gzip.compress(rows.encode()))

    result = _scores(provider, "mlb", "Dodgers")
    assert _found(result) == [
        ("Los Angeles Dodgers at Toronto Blue Jays", "Los Angeles Dodgers 5, Toronto Blue Jays 4")
    ]
    assert result["games"][0]["round"] == "World Series"


def test_a_table_is_kept_for_a_while() -> None:
    asked: list[str] = []

    def provider(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return _files(request)

    for team in ("Broncos", "Chiefs"):
        _scores(provider, "nfl", team)
    assert asked == ["github.com", "release-assets.githubusercontent.com"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(302, headers={"Location": "https://elsewhere.example/games.csv"}),
        httpx.Response(302, headers={"Location": "http://github.com/games.csv"}),
        httpx.Response(302, headers={"Location": "/again"}),
        httpx.Response(500),
        httpx.Response(200, content=b"\x1f\x8b broken"),
    ],
)
def test_a_table_that_cannot_be_read(answer: httpx.Response) -> None:
    with pytest.raises(HTTPException) as failed:
        _scores(lambda _request: answer, "nfl")
    assert failed.value.status_code == 502
    assert "nflverse" in failed.value.detail


def test_a_table_over_the_limit(monkeypatch) -> None:
    monkeypatch.setattr(upstream, "MAX_FILE_BYTES", 100)
    with pytest.raises(HTTPException, match="could not be read"):
        _scores(_files, "nfl")


# ---------- SportScore ----------


def _match(home: str, away: str, time: str, status: str, *points: Any, **more: Any) -> dict:
    home_score, away_score = points or (None, None)
    return {
        "home": home,
        "away": away,
        "time": time,
        "status": status,
        "status_text": status.capitalize(),
        "home_score": home_score,
        "away_score": away_score,
        "competition": "National Basketball Association",
        "competition_slug": "national-basketball-association",
    } | more


NBA = {
    "2026-12-25": [
        # Christmas Eve in Denver.
        _match("Boston Celtics", "Miami Heat", "2026-12-25T01:00:00Z", "finished", "99", "98"),
        _match("New York Knicks", "Chicago Bulls", "2026-12-25T17:00:00Z", "finished", "110", "101"),
    ],
    "2026-12-26": [
        _match("Utah Jazz", "Dallas Mavericks", "2026-12-26T02:00:00Z", "finished", "110", "102"),
        _match(
            "Denver Nuggets", "Phoenix Suns", "2026-12-26T20:30:00Z", "live", "55", "50",
            status_text="Half time",
        ),
    ],
    "2026-12-27": [
        _match("Orlando Magic", "Atlanta Hawks", "2026-12-27T00:00:00Z", "upcoming"),
        _match("Houston Rockets", "Utah Jazz", "2026-12-28T01:00:00Z", "upcoming"),
    ],
}  # fmt: skip


def _sportscore(request: httpx.Request) -> httpx.Response:
    assert request.url.host == "sportscore.com"
    params = request.url.params
    # A user's time zone or town is nobody's business.
    assert "Denver" not in str(params) and "America" not in str(params)
    if request.url.path == "/api/v1/fixtures/":
        assert params["competition"] == "national-basketball-association"
        return httpx.Response(200, json={"matches": NBA.get(params["date"], [])})
    if request.url.path == "/api/v1/search/":
        names = ["Utah State Aggies", "Utah Jazz", "Utah Utes"] if "Utah" in params["q"] else []
        teams = [{"name": name, "slug": name.lower().replace(" ", "-")} for name in names]
        return httpx.Response(200, json={"teams": teams})
    assert request.url.path == "/api/widget/team/"
    matches = [match for day in NBA.values() for match in day if "Utah Jazz" in match.values()]
    return httpx.Response(200, json={"matches": matches if params["slug"] == "utah-jazz" else []})


def test_last_night_is_a_day_of_the_user() -> None:
    result = _scores(_sportscore, "nba", day=date(2026, 12, 25))
    assert _found(result) == [
        ("Chicago Bulls at New York Knicks", "New York Knicks 110, Chicago Bulls 101"),
        ("Dallas Mavericks at Utah Jazz", "Utah Jazz 110, Dallas Mavericks 102"),
    ]
    assert result["sources"] == [
        {"name": "Powered by SportScore", "url": "https://sportscore.com/"}
    ]


def test_a_game_being_played_has_a_score_and_no_winner() -> None:
    result = _scores(_sportscore, "nba", day=date(2026, 12, 26))
    playing, coming = result["games"]
    assert playing["status"] == scores.PLAYING
    assert playing["score"] == "Denver Nuggets 55, Phoenix Suns 50"
    assert playing["part_of_the_game"] == "Half time"
    assert "winner" not in playing
    assert coming["status"] == scores.TO_COME
    assert "score" not in coming


def test_no_day_is_yesterday_and_today() -> None:
    assert len(_scores(_sportscore, "nba")["games"]) == 4


def test_a_basketball_day_without_games() -> None:
    result = _scores(_sportscore, "nba", day=date(2026, 12, 23))
    assert result["games"] == []
    assert "no NBA games on Wednesday, December 23, 2026" in result["note"]


@pytest.mark.parametrize("asked", ["Utah", "Utah Jazz"])
def test_a_basketball_team(asked: str) -> None:
    """Utah has three teams of that name, and one of them plays in the NBA."""
    result = _scores(_sportscore, "nba", asked)
    assert result["team"] == "Utah Jazz"
    assert _found(result) == [
        ("Dallas Mavericks at Utah Jazz", "Utah Jazz 110, Dallas Mavericks 102"),
        ("Utah Jazz at Houston Rockets", "not started yet"),
    ]
    assert result["note"] == "No game of Utah Jazz is being played right now."


def test_a_draw_that_penalties_decided() -> None:
    shoot_out = {"home_shootout_score": 3, "away_shootout_score": 4}
    match = _match("Home", "Away", "2026-11-20T03:10:00Z", "finished", "1", "1", **shoot_out)
    game = scores._sportscore_game(match)
    assert game is not None
    assert game.shown()["winner"] == "Away, 4 to 3 on penalties"


def test_a_game_whose_time_is_not_set() -> None:
    """It stands at midnight where it is played, which is the evening before in Denver."""
    midnight = _match("UCF Knights", "Utah Utes", "2026-12-27T05:00:00Z", "upcoming")
    late = _match("Hawaii Rainbow Warriors", "Utah Utes", "2026-12-27T05:00:00Z", "upcoming")
    first, second = (scores._sportscore_game(match) for match in (midnight, late))
    assert first is not None and second is not None
    assert (first.starts, first.day) == (None, date(2026, 12, 27))
    assert first.shown()["start_time"] == "not set yet in this source"
    assert second.starts is not None


def test_a_team_nobody_knows_and_a_question_too_wide() -> None:
    with pytest.raises(HTTPException) as missing:
        _scores(_sportscore, "nba", "Narnia Lions")
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as wide:
        _scores(_sportscore, "soccer")
    assert wide.value.status_code == 422


def test_a_long_list_keeps_what_has_been_played() -> None:
    played = [
        _match(f"Home {at}", f"Away {at}", f"2026-12-26T19:{at:02}:00Z", "finished", "2", "1")
        for at in range(30)
    ]
    coming = [
        _match(f"Home {at}", f"Away {at}", f"2026-12-26T23:{at:02}:00Z", "upcoming")
        for at in range(30, 60)
    ]

    def provider(request: httpx.Request) -> httpx.Response:
        same_day = request.url.params["date"] == "2026-12-26"
        return httpx.Response(200, json={"matches": played + coming if same_day else []})

    result = _scores(provider, "mens_college_basketball", day=date(2026, 12, 26))
    assert len(result["games"]) == scores.MAX_GAMES
    assert sum(game["status"] == "final" for game in result["games"]) == 30
    assert "60 men's college basketball games were found" in result["note"]


def test_the_service_answers(monkeypatch) -> None:
    from app import main

    async def run() -> list[httpx.Response]:
        provider = httpx.MockTransport(_sportscore)
        async with httpx.AsyncClient(transport=provider) as source:
            main.app.state.http = source
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://live") as client:
                asked = {"league": "nba", "day": "2026-12-25", "time_zone": DENVER}
                return [
                    await client.get("/scores", params=asked | changed)
                    for changed in ({}, {"league": "nhl"}, {"time_zone": "Mars/Base One"})
                ]

    answer, *refused = asyncio.run(run())
    assert answer.status_code == 200
    assert len(answer.json()["games"]) == 2
    assert [response.status_code for response in refused] == [422, 422]
