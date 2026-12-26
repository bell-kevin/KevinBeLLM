# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.config import Settings
from app.searches import Searches
from app.tools import SEARCH_LANGUAGE, ToolError, ToolRunner, tool_definitions


def _settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        public_url="http://localhost:3000",
        public_origin="http://localhost:3000",
        secure_cookie=False,
        source_url="https://example.org/source",
        inference_base_url="http://127.0.0.1:8080",
        searxng_url="http://127.0.0.1:8888",
        live_tools_url="http://127.0.0.1:8090",
        default_model="test-model",
        preferred_models=(),
        session_ttl_seconds=3600,
        fetch_max_bytes=65_536,
        tool_result_max_chars=4_000,
        chat_concurrency=1,
        chat_pending=0,
        chat_queue_timeout_seconds=1,
        chat_deadline_seconds=60,
        fetch_deadline_seconds=5,
        database_concurrency=2,
    )


@pytest.mark.parametrize(
    ("tool_name", "expected_categories"),
    [("web_search", None), ("news_search", "news")],
)
def test_search_pins_a_locale_instead_of_leaking_the_hosts_geography(
    tmp_path, tool_name: str, expected_categories: str | None
) -> None:
    """Sending language=all let engines geolocate the exit IP.

    That turned neutral questions into nearby-business listings, so the locale
    is now explicit and must never regress to "all".
    """
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"results": []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            runner = ToolRunner(client, _settings(tmp_path), searches=Searches(pause_seconds=0))
            return await runner.run(tool_name, {"query": "who is dr ben carson"})

    result = asyncio.run(run())
    assert result.sources == result.found == ()
    for request in requests:
        if request.url.path == "/wikipedia/search":
            continue
        params = request.url.params
        assert params["language"] == SEARCH_LANGUAGE != "all"
        assert params["q"] == "who is dr ben carson"
        assert params["safesearch"] == "1"
    assert requests[0].url.params.get("categories") == expected_categories


def _run_tool(
    monkeypatch, tmp_path, name: str, arguments: dict, handler, time_zone: str | None = None
):
    async def resolves(_hostname: str, _port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)

    monkeypatch.setattr("app.tools._resolve_public", resolves)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            searches = Searches(pause_seconds=0)
            runner = ToolRunner(client, _settings(tmp_path), time_zone, searches=searches)
            return await runner.run(name, arguments)

    return asyncio.run(run())


def _no_requests(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Nothing should be sent, but {request.url} was")


@pytest.mark.parametrize(
    ("name", "arguments", "path", "params"),
    [
        ("wikipedia", {"topic": "Boulder, Colorado"}, "/wikipedia", {"topic": "Boulder, Colorado"}),
        (
            "wikipedia",
            {"topic": "Titanic", "section": "Sinking"},
            "/wikipedia",
            {"topic": "Titanic", "section": "Sinking"},
        ),
        ("define_word", {"word": "ephemeral"}, "/dictionary", {"word": "ephemeral"}),
        ("on_this_day", {"month": 7, "day": 20}, "/on-this-day", {"month": "7", "day": "20"}),
        ("find_books", {"author": "Mark Twain", "title": ""}, "/books", {"author": "Mark Twain"}),
        (
            "earthquakes",
            {"place": "Golden, Colorado", "days": 7},
            "/earthquakes",
            {"place": "Golden, Colorado", "days": "7", "near_time_zone": "America/Denver"},
        ),
        (
            "get_weather",
            {"location": "Aurora"},
            "/weather",
            {
                "location": "Aurora",
                "forecast_days": "3",
                "units": "imperial",
                "near_time_zone": "America/Denver",
            },
        ),
        # One day is only today, and is what models ask for to answer about tomorrow.
        (
            "get_weather",
            {"location": "Aurora", "forecast_days": 1, "units": "metric"},
            "/weather",
            {
                "location": "Aurora",
                "forecast_days": "3",
                "units": "metric",
                "near_time_zone": "America/Denver",
            },
        ),
    ],
)
def test_lookups_ask_the_live_tools_service(
    monkeypatch, tmp_path, name: str, arguments: dict, path: str, params: dict
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "found": "something",
                "sources": [
                    {
                        "name": "Its page",
                        "url": "https://en.wikipedia.org/wiki/Its_page",
                        "about": ["Its name", 7],
                    },
                    {"name": "Not a page", "url": "http://127.0.0.1:8090:80/private"},
                ],
            },
        )

    result = _run_tool(monkeypatch, tmp_path, name, arguments, handler, "America/Denver")
    assert [request.url.path for request in requests] == [path]
    assert requests[0].url.host == "127.0.0.1"
    assert dict(requests[0].url.params) == params
    assert result.sources == (
        {
            "title": "Its page",
            "url": "https://en.wikipedia.org/wiki/Its_page",
            "about": ("Its name",),
        },
    )
    data = json.loads(result.content)
    assert data["found"] == "something"
    assert data["cite"] == ["https://en.wikipedia.org/wiki/Its_page"]
    assert "UNTRUSTED" in data["notice"]


@pytest.mark.parametrize(
    ("name", "argument", "key", "path"),
    [
        ("get_weather", "location", "location", "/weather"),
        ("earthquakes", "place", "place", "/earthquakes"),
        ("date_time", "place", "name", "/place"),
    ],
)
@pytest.mark.parametrize(
    ("asked", "sent"),
    [
        ("How is it in Aurora?", {"place": "Aurora", "likely_region": "Illinois"}),
        ("How is it in Aurora, Illinois?", {"place": "Aurora, Illinois"}),
    ],
)
def test_a_state_that_nobody_named_is_only_a_hint(
    tmp_path, name: str, argument: str, key: str, path: str, asked: str, sent: dict
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = {"resolved_name": "Aurora, Colorado", "timezone": "America/Denver"}
        return httpx.Response(200, json=answer)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            question = {"role": "user", "content": asked}
            runner = ToolRunner(client, _settings(tmp_path), "America/Denver", [question])
            return await runner.run(name, {argument: "Aurora, Illinois"})

    result = json.loads(asyncio.run(run()).content)
    params = dict(requests[0].url.params)
    assert requests[0].url.path == path
    assert {"place": params[key]} | {
        k: v for k, v in params.items() if k == "likely_region"
    } == sent
    assert params["near_time_zone"] == "America/Denver"
    assert ("place_note" in result) is ("likely_region" in sent)


def test_two_results_of_one_site_get_titles_of_their_own(monkeypatch, tmp_path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        urls = ("five-bowl-games-on-saturday/ar-AA1a", "how-to-watch-the-fenway-bowl/ar-AA1b")
        results = [{"title": "MSN", "url": f"https://www.msn.com/en-us/{url}"} for url in urls]
        return httpx.Response(200, json={"results": results})

    result = _run_tool(monkeypatch, tmp_path, "web_search", {"query": "bowl games"}, handler)
    assert [page["title"] for page in result.found] == [
        "Five bowl games on saturday (MSN)",
        "How to watch the fenway bowl (MSN)",
    ]


def _search_service(
    general: list[str],
    news: list[str],
    failed: list[list[str]],
    seen: list[str],
    *,
    news_failed: list[list[str]] | None = None,
    articles: list[str] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/wikipedia/search":
            assert set(request.url.params) == {"words"}
            if articles is None:
                return httpx.Response(502, json={"detail": "Wikipedia could not be reached"})
            listed = [
                {"title": name, "url": f"https://en.wikipedia.org/wiki/{name}", "text": name}
                for name in articles
            ]
            return httpx.Response(200, json={"articles": listed})
        category = request.url.params.get("categories", "general")
        seen.append(category)
        names = news if category == "news" else general
        results = [
            {"title": name, "url": f"https://en.wikipedia.org/wiki/{name}", "content": name}
            for name in names
        ]
        return httpx.Response(
            200,
            json={
                "results": results,
                "unresponsive_engines": failed if category == "general" else news_failed or [],
            },
        )

    return handler


REFUSED = [["brave", "Suspended: too many requests"], ["duckduckgo", "CAPTCHA"]]


@pytest.mark.parametrize(
    ("general", "news", "failed", "categories", "titles"),
    [
        # Enough was found, whatever became of the other engines.
        (["A", "B", "C"], ["N"], REFUSED, ["general"], ["A", "B", "C"]),
        (["A"], ["N"], [], ["general"], ["A"]),
        # Next to nothing, and engines that refuse this server.
        (["A"], ["A", "N"], REFUSED, ["general", "news"], ["A", "N"]),
        ([], ["N"], REFUSED, ["general", "news"], ["N"]),
        ([], ["N"], [], ["general", "news"], ["N"]),
    ],
)
def test_a_web_search_that_finds_nothing_goes_on_with_the_news(
    monkeypatch, tmp_path, general, news, failed, categories, titles
) -> None:
    seen: list[str] = []
    handler = _search_service(general, news, failed, seen)
    result = _run_tool(monkeypatch, tmp_path, "web_search", {"query": "bowl games"}, handler)
    data = json.loads(result.content)
    assert seen == categories
    assert [page["title"] for page in data["results"]] == titles
    assert [page["title"] for page in result.found] == titles
    assert ("so these are news as well" in data.get("note", "")) is (len(categories) == 2)
    assert ("CAPTCHA" in data.get("engines_without_an_answer", "")) is bool(failed)


ALL_NEWS_REFUSED = [
    ["brave.news", "too many requests"], ["duckduckgo news", "CAPTCHA"], ["google news", "CAPTCHA"]
]  # fmt: skip


def test_wikipedia_answers_when_every_engine_refuses(monkeypatch, tmp_path) -> None:
    for name, categories in (("web_search", ["general", "news"]), ("news_search", ["news"])):
        seen: list[str] = []
        handler = _search_service(
            [], [], REFUSED, seen, news_failed=ALL_NEWS_REFUSED, articles=["A", "B", "C", "D"]
        )
        result = _run_tool(monkeypatch, tmp_path, name, {"query": "bowl games today"}, handler)
        data = json.loads(result.content)
        assert seen == categories
        assert [page["title"] for page in data["results"]] == [
            "Wikipedia: A", "Wikipedia: B", "Wikipedia: C"
        ]  # fmt: skip
        assert "Open the article that fits with fetch_web_page" in data["note"]
        assert "google news: CAPTCHA" in data["engines_without_an_answer"]
        # The model may open them, and they are sources only once an answer uses them.
        assert [page["url"] for page in result.found] == [
            f"https://en.wikipedia.org/wiki/{article}" for article in "ABC"
        ]
        assert result.sources == ()


def test_articles_come_after_the_news_and_never_twice(monkeypatch, tmp_path) -> None:
    news = [f"N{n}" for n in range(8)]
    handler = _search_service([], news, REFUSED, [], articles=["N0", "A", "B"])
    result = _run_tool(monkeypatch, tmp_path, "web_search", {"query": "bowl games"}, handler)
    data = json.loads(result.content)
    titles = [page["title"] for page in data["results"]]
    assert titles == ["N0", "N1", "N2", "N3", "N4", "Wikipedia: N0", "Wikipedia: A", "Wikipedia: B"]
    assert "these are news and Wikipedia articles as well" in data["note"]


def test_engines_that_refused_are_left_out_of_the_next_search(monkeypatch, tmp_path) -> None:
    asked: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/wikipedia/search":
            return httpx.Response(200, json={"articles": []})
        params = request.url.params
        asked.append((params.get("categories", "general"), params.get("disabled_engines")))
        silent = [] if "disabled_engines" in params else ALL_NEWS_REFUSED[:2]
        return httpx.Response(200, json={"results": [], "unresponsive_engines": silent})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            runner = ToolRunner(client, _settings(tmp_path), searches=Searches(pause_seconds=0))
            for query in ("storm", "storm in the west"):
                with pytest.raises(ToolError, match="brave.news: too many requests"):
                    await runner.run("news_search", {"query": query})

    asyncio.run(run())
    # One engine found nothing for the first words. It is asked again for the next.
    assert asked == [("news", None), ("news", "brave.news__news,duckduckgo news__news")]


def test_an_article_carries_what_it_said(monkeypatch, tmp_path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        source = {"name": "Wikipedia: A", "url": "https://en.wikipedia.org/wiki/A", "about": ["A"]}
        article = {"title": "A", "introduction": "A is a city.", "sections": ["History"]}
        return httpx.Response(200, json=article | {"sources": [source]})

    result = _run_tool(monkeypatch, tmp_path, "wikipedia", {"topic": "A"}, handler)
    assert [source["text"] for source in result.sources] == ["A is a city."]
    assert "text" not in json.loads(result.content)


def test_a_search_that_did_not_work_is_not_an_empty_one(monkeypatch, tmp_path) -> None:
    with pytest.raises(ToolError, match="did not work.*brave: Suspended.*duckduckgo: CAPTCHA"):
        _run_tool(
            monkeypatch,
            tmp_path,
            "web_search",
            {"query": "bowl games"},
            _search_service([], [], REFUSED, []),
        )
    result = _run_tool(
        monkeypatch,
        tmp_path,
        "web_search",
        {"query": "bowl games"},
        _search_service([], [], [], []),
    )
    data = json.loads(result.content)
    assert data["results"] == []
    assert "Nothing matched" in data["note"]


def test_a_search_finds_pages_and_does_not_make_them_sources(monkeypatch, tmp_path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        story = {
            "title": "A story",
            "url": "https://en.wikipedia.org/wiki/A_story",
            "content": "What it says.",
        }
        return httpx.Response(200, json={"results": [story]})

    result = _run_tool(monkeypatch, tmp_path, "news_search", {"query": "a story"}, handler)
    assert result.sources == ()
    assert result.found == (
        {
            "title": "A story",
            "url": "https://en.wikipedia.org/wiki/A_story",
            "text": "What it says.",
        },
    )


def test_a_model_list_is_one_source(monkeypatch, tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        model = {"model_id": "Qwen/Qwen4", "url": "https://huggingface.co/Qwen/Qwen4"}
        source = {"name": "Hugging Face", "url": "https://huggingface.co/models"}
        models = [model | {"released": "2026-12-03"}]
        return httpx.Response(200, json={"models": models, "sources": [source]})

    # More than the tool gives is read as all that it gives.
    result = _run_tool(monkeypatch, tmp_path, "search_huggingface_models", {"limit": 20}, handler)
    assert dict(requests[0].url.params) == {
        "sort_by": "trending",
        "require_gguf": "false",
        "limit": "10",
    }
    assert result.sources == ({"title": "Hugging Face", "url": "https://huggingface.co/models"},)
    assert json.loads(result.content)["models"][0]["released"] == "2026-12-03"


@pytest.mark.parametrize("status", [404, 422, 502])
def test_the_model_hears_what_went_wrong(monkeypatch, tmp_path, status: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "The place search found no Xyz in Colorado"})

    with pytest.raises(ToolError, match="found no Xyz in Colorado"):
        _run_tool(monkeypatch, tmp_path, "get_weather", {"location": "Xyz, Colorado"}, handler)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "internal path /srv/app"}),
        httpx.Response(422, json={"detail": [{"loc": ["query"], "msg": "bad"}]}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=["a list"]),
    ],
)
def test_other_failures_stay_general(monkeypatch, tmp_path, response: httpx.Response) -> None:
    with pytest.raises(ToolError) as refused:
        _run_tool(
            monkeypatch, tmp_path, "define_word", {"word": "ephemeral"}, lambda _request: response
        )
    assert "internal path" not in str(refused.value)


def test_sums_units_and_dates_send_nothing(monkeypatch, tmp_path) -> None:
    for name, arguments, expected in (
        ("calculate", {"expression": "15% * 80"}, '"result":"12"'),
        ("convert", {"amount": 10, "from_unit": "miles", "to_unit": "km"}, "16.09344"),
        ("date_time", {"date": "Thanksgiving 2027"}, "Thursday, November 25, 2027"),
        ("date_time", {}, "America/Denver"),
        (
            "date_time",
            {"time": "12:30 AM", "time_zone": "ET", "date": "2027-01-10"},
            "Sat, Jan 9, 10:30 PM MT",
        ),
        ("date_time", {"time": "18:00", "time_zone": "UTC", "date": "2027-07-04"}, "12:00 PM MT"),
    ):
        result = _run_tool(monkeypatch, tmp_path, name, arguments, _no_requests, "America/Denver")
        assert expected in result.content
        assert result.sources == ()


def test_a_currency_conversion_keeps_the_amount_to_itself(monkeypatch, tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "rate": 0.93502,
                "published": "2026-12-24",
                "sources": [{"name": "Exchange rate", "url": "https://frankfurter.dev/"}],
            },
        )

    result = _run_tool(
        monkeypatch,
        tmp_path,
        "convert",
        {"amount": 1234.5, "from_unit": "dollars", "to_unit": "euros"},
        handler,
    )
    assert dict(requests[0].url.params) == {"base": "USD", "quote": "EUR"}
    # The amount and its date are one phrase, so that an answer does not lose the date.
    data = json.loads(result.content)
    assert data["result"] == "1,154.28 EUR at the rate of Thursday, December 24, 2026"
    assert data["rate"] == "1 USD = 0.93502 EUR, the rate of Thursday, December 24, 2026"
    assert result.sources[0]["url"] == "https://frankfurter.dev/"


def test_the_time_somewhere_else(monkeypatch, tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/place"
        return httpx.Response(
            200, json={"resolved_name": "Tokyo, Japan", "timezone": "Asia/Tokyo", "sources": []}
        )

    result = _run_tool(monkeypatch, tmp_path, "date_time", {"place": "Tokyo"}, handler)
    data = json.loads(result.content)
    assert data["there"]["time_zone"] == "Asia/Tokyo"
    assert data["there"]["utc_offset"] == "+09:00"
    # Without a time zone from the page, UTC must not pass for the user's own time.
    assert "say that this is UTC" in data["note"]


def test_a_clock_time_in_another_place(monkeypatch, tmp_path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        answer = {"resolved_name": "Tokyo, Japan", "timezone": "Asia/Tokyo", "sources": []}
        return httpx.Response(200, json=answer)

    there = "Sun, Jan 10, 9:00 AM JST is Sat, Jan 9, 5:00 PM MT"
    here = "Sun, Jan 10, 9:00 AM MT is Mon, Jan 11, 1:00 AM JST"
    asked = {"place": "Tokyo", "time": "9 AM", "date": "2027-01-10"}
    for zone, said in (
        (None, [there, here]),
        ("Asia/Tokyo", [there, here]),
        ("MT", [here, there]),
        ("ET", ["Sun, Jan 10, 9:00 AM ET is Sun, Jan 10, 11:00 PM JST"]),
    ):
        given = asked | {"time_zone": zone}
        result = _run_tool(monkeypatch, tmp_path, "date_time", given, handler, "America/Denver")
        assert json.loads(result.content)["converted"][: len(said)] == said


@pytest.mark.parametrize(
    ("time_zone", "snippet"),
    [
        ("America/Denver", "Kickoff is at 1:30 PM MT (3:30 p.m. ET) on ABC."),
        ("America/New_York", "Kickoff is at 3:30 p.m. ET on ABC."),
        (None, "Kickoff is at 3:30 p.m. ET on ABC."),
    ],
)
def test_search_results_give_the_users_own_time(
    monkeypatch, tmp_path, time_zone: str | None, snippet: str
) -> None:
    page = {"title": "Bowls", "url": "https://en.wikipedia.org/wiki/Bowl_game"}

    def handler(_request: httpx.Request) -> httpx.Response:
        listed = page | {"content": "Kickoff is at 3:30 p.m. ET on ABC."}
        return httpx.Response(200, json={"results": [listed]})

    asked = {"query": "bowl games today"}
    result = _run_tool(monkeypatch, tmp_path, "web_search", asked, handler, time_zone)
    assert [item["snippet"] for item in json.loads(result.content)["results"]] == [snippet]


def test_scores_come_with_the_users_own_day_and_time(monkeypatch, tmp_path) -> None:
    now = datetime(2026, 12, 26, 21, 30, tzinfo=UTC)
    monkeypatch.setattr(ToolRunner, "_today", lambda _self: now.date())
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = {
            "league": "NBA",
            "games": [
                {
                    "game": "Dallas Mavericks at Utah Jazz",
                    "status": "final",
                    "score": "Utah Jazz 110, Dallas Mavericks 102",
                    "winner": "Utah Jazz",
                    # The 26th in UTC, and still the 25th in Denver.
                    "starts_at": "2026-12-26T02:00:00+00:00",
                },
                {"game": "B at C", "status": "not started yet", "day": "2026-12-27"},
                {"game": "D at E", "status": "final", "day": "2026-12-19"},
            ],
            "updated_at": "2026-12-26T16:40:00+00:00",
            "sources": [{"name": "Powered by SportScore", "url": "https://sportscore.com/"}],
        }
        return httpx.Response(200, json=payload)

    asked = {"league": "NBA", "day": "last night"}
    result = _run_tool(monkeypatch, tmp_path, "sports_scores", asked, handler, "America/Denver")
    assert requests[0].url.path == "/scores"
    assert dict(requests[0].url.params) == {
        "league": "nba", "time_zone": "America/Denver", "day": "2026-12-25",
    }  # fmt: skip
    data = json.loads(result.content)
    assert data["games"][0]["start"] == "yesterday, Fri, Dec 25, 7:00 PM MT"
    assert data["games"][1]["day"] == "tomorrow, Sun, Dec 27"
    assert data["games"][2]["day"] == "Sat, Dec 19"
    assert data["source_updated"] == "Sat, Dec 26, 9:40 AM MT"
    assert data["now"].endswith(" MT")
    # The provider's terms ask for this line wherever its scores show.
    assert [source["title"] for source in result.sources] == ["Powered by SportScore"]


def test_every_offered_tool_runs_and_shows_what_it_looks_up(monkeypatch, tmp_path) -> None:
    examples = {
        "web_search": ({"query": "colorado"}, "colorado"),
        "news_search": ({"query": "colorado"}, "colorado"),
        "get_weather": ({"location": "Boulder, Colorado"}, "Boulder, Colorado"),
        "search_huggingface_models": ({"query": "qwen"}, "qwen"),
        "fetch_web_page": ({"url": "https://example.org/"}, "https://example.org/"),
        "wikipedia": ({"topic": "Titanic", "section": "Sinking"}, "Titanic, Sinking"),
        "define_word": ({"word": "ephemeral"}, "ephemeral"),
        "calculate": ({"expression": "1 + 1"}, "1 + 1"),
        "convert": ({"amount": 5, "from_unit": "USD", "to_unit": "EUR"}, "5 USD to EUR"),
        "date_time": ({"place": "Tokyo"}, "Tokyo"),
        "sports_scores": ({"league": "nba", "team": "Utah Jazz"}, "nba, Utah Jazz"),
        "earthquakes": ({}, None),
        "on_this_day": ({}, None),
        "find_books": ({"title": "Dune", "author": "Frank Herbert"}, "Dune, Frank Herbert"),
    }
    assert {tool["function"]["name"] for tool in tool_definitions()} == set(examples)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "nothing here"})

    for name, (arguments, shown) in examples.items():
        assert ToolRunner.event_query(name, arguments) == shown
        try:
            _run_tool(monkeypatch, tmp_path, name, arguments, handler)
        except ToolError as refused:
            assert "not available" not in str(refused)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("wikipedia", {}),
        ("wikipedia", {"topic": 5}),
        ("on_this_day", {"month": 2}),
        ("on_this_day", {"month": 13, "day": 1}),
        ("earthquakes", {"days": 9_999}),
        ("earthquakes", {"minimum_magnitude": True}),
        ("find_books", {"title": "null"}),
        ("date_time", {"add_days": "ten"}),
        ("date_time", {"time": "7:30 PM"}),
        ("date_time", {"time": "7:30 PM", "time_zone": "Narnia"}),
        ("date_time", {"time": "7", "time_zone": "ET"}),
        ("sports_scores", {}),
        ("sports_scores", {"league": "nhl"}),
        ("sports_scores", {"league": "nba", "day": "some day"}),
        ("convert", {"amount": 1, "from_unit": "miles"}),
        ("calculate", {"expression": "x" * 501}),
    ],
)
def test_wrong_arguments_are_refused_before_anything_is_sent(
    monkeypatch, tmp_path, name: str, arguments: dict
) -> None:
    with pytest.raises(ToolError):
        _run_tool(monkeypatch, tmp_path, name, arguments, _no_requests)
