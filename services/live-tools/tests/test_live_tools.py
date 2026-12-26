# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live-data service against recorded shapes of its providers' answers.

No test reaches the network: every provider is a function that returns what the real one
returned when this was written, cut down to the fields that matter.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app import lookups, main, upstream
from app.lookups import away_from, split_article, tidy_extract
from app.places import Place, split_place
from app.weather import aqi_band, day_condition


Provider = Callable[[httpx.Request], httpx.Response]


def _get(monkeypatch, path: str, provider: Provider, **params: Any) -> httpx.Response:
    monkeypatch.setattr(upstream, "RETRY_DELAY_SECONDS", 0)

    async def run() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as upstream_client:
            main.app.state.http = upstream_client
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://live-tools"
            ) as client:
                return await client.get(path, params=params)

    return asyncio.run(run())


# ---------- Places ----------


def _town(name: str, state: str, zone: str, population: int, **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "latitude": 39.72943,
        "longitude": -104.83192,
        "admin1": state,
        "country": "United States",
        "country_code": "US",
        "timezone": zone,
        "population": population,
    } | more


AURORAS = [
    _town("Aurora", "Illinois", "America/Chicago", 180_542),
    _town("Aurora", "Colorado", "America/Denver", 386_261, admin2="Arapahoe"),
    _town("Aurora", "Ohio", "America/New_York", 15_548),
]
PARISES = [
    _town(
        "Paris", "Île-de-France", "Europe/Paris", 2_138_551, country="France", country_code="FR"
    ),
    _town("Paris", "Texas", "America/Chicago", 24_782),
]


@pytest.mark.parametrize(
    ("text", "name", "regions"),
    [
        ("Aurora, Colorado", "Aurora", ["Colorado"]),
        ("santa Fe NM", "santa Fe", ["New Mexico"]),
        ("Charleston West Virginia", "Charleston", ["West Virginia"]),
        ("West Virginia", "West Virginia", []),
        ("London, Ontario, Canada", "London", ["Ontario", "Canada"]),
        ("Washington, D.C.", "Washington", ["D.C."]),
        ("Paris", "Paris", []),
        ("80012", "80012", []),
    ],
)
def test_places_are_split_into_name_and_region(text: str, name: str, regions: list[str]) -> None:
    assert split_place(text) == (name, regions)


@pytest.mark.parametrize(
    ("asked", "zone", "results", "resolved"),
    [
        # The list has Illinois first, whoever asks.
        ("Aurora", "America/Denver", AURORAS, "Aurora, Colorado"),
        ("Aurora", "America/Boise", AURORAS, "Aurora, Colorado"),
        ("Aurora", "America/Chicago", AURORAS, "Aurora, Illinois"),
        ("Aurora", None, AURORAS, "Aurora, Illinois"),
        # Much too small next to the first one to be what was meant.
        ("Aurora", "America/New_York", AURORAS, "Aurora, Illinois"),
        ("Paris", "America/Chicago", PARISES, "Paris, Île-de-France, France"),
        # A named state settles it.
        ("Aurora, Illinois", "America/Denver", AURORAS, "Aurora, Illinois"),
        ("Paris TX", "America/Denver", PARISES, "Paris, Texas"),
        ("Aurora, Colorado, USA", None, AURORAS, "Aurora, Colorado"),
    ],
)
def test_the_town_that_was_meant(
    monkeypatch, asked: str, zone: str | None, results: list[dict], resolved: str
) -> None:
    requests: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"results": results})

    params = {"name": asked} | ({"near_time_zone": zone} if zone else {})
    response = _get(monkeypatch, "/place", provider, **params)
    assert response.json()["resolved_name"] == resolved
    # The time zone is used here and never sent on.
    assert not any("zone" in key or value == zone for key, value in requests[0].url.params.items())


@pytest.mark.parametrize(
    ("asked", "guess", "zone", "results", "resolved"),
    [
        # Whichever state is guessed, the town on the user's clock is the one that is meant.
        ("Aurora", "Illinois", "America/Denver", AURORAS, "Aurora, Colorado"),
        ("Aurora", "OH", "America/Denver", AURORAS, "Aurora, Colorado"),
        ("Aurora", "Colorado", "America/Denver", AURORAS, "Aurora, Colorado"),
        ("Aurora", "Nevada", "America/Denver", AURORAS, "Aurora, Colorado"),
        ("Aurora", "Ohio, USA", "America/Chicago", AURORAS, "Aurora, Illinois"),
        # The guess helps where no such town is near.
        ("Aurora", "Colorado", "Asia/Tokyo", AURORAS, "Aurora, Colorado"),
        ("Aurora", "Colorado", None, AURORAS, "Aurora, Colorado"),
        ("Aurora", "Nevada", None, AURORAS, "Aurora, Illinois"),
        ("Paris", "France", "America/Chicago", PARISES, "Paris, Île-de-France, France"),
        # What was named still holds.
        ("Aurora, Illinois", "USA", "America/Denver", AURORAS, "Aurora, Illinois"),
        ("Aurora, USA", "Ohio", "America/Denver", AURORAS, "Aurora, Colorado"),
    ],
)
def test_a_guessed_state_gives_way_to_the_town_nearby(
    monkeypatch, asked: str, guess: str, zone: str | None, results: list[dict], resolved: str
) -> None:
    requests: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"results": results})

    params = {"name": asked, "likely_region": guess} | ({"near_time_zone": zone} if zone else {})
    response = _get(monkeypatch, "/place", provider, **params).json()
    assert response["resolved_name"] == resolved
    # The provider is asked for the name alone.
    assert requests[0].url.params["name"] == asked.split(",")[0]
    assert not any("region" in key for key in requests[0].url.params)


def test_the_first_town_can_have_a_longer_name(monkeypatch) -> None:
    towns = [
        _town("City of Aurora", "Ontario", "America/Toronto", 255_324),
        _town("Aurora", "Colorado", "America/Denver", 113_166),
    ]

    def resolved(zone: str) -> str:
        return _get(
            monkeypatch,
            "/place",
            lambda _request: httpx.Response(200, json={"results": towns}),
            name="Aurora",
            near_time_zone=zone,
        ).json()["resolved_name"]

    assert resolved("America/Denver") == "Aurora, Colorado"
    assert resolved("Asia/Tokyo") == "City of Aurora, Ontario"


def test_a_country_needs_no_comma(monkeypatch) -> None:
    asked: list[str] = []

    def provider(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["name"])
        return httpx.Response(200, json={"results": PARISES if asked[-1] == "Paris" else []})

    response = _get(
        monkeypatch, "/place", provider, name="Paris France", near_time_zone="America/Chicago"
    )
    assert response.json()["resolved_name"] == "Paris, Île-de-France, France"
    assert asked == ["Paris France", "Paris"]
    response = _get(monkeypatch, "/place", provider, name="Paris Mars")
    assert response.status_code == 404
    assert "no Paris in Mars" in response.json()["detail"]


def test_a_town_in_the_wrong_state_is_never_used(monkeypatch) -> None:
    response = _get(
        monkeypatch,
        "/place",
        lambda _request: httpx.Response(200, json={"results": AURORAS}),
        name="Aurora, Nevada",
    )
    assert response.status_code == 404
    assert "no Aurora in Nevada" in response.json()["detail"]
    assert "Aurora, Colorado" in response.json()["detail"]


# ---------- Weather ----------


@pytest.mark.parametrize(
    ("code", "chance", "cloud", "words"),
    [
        # Drizzle in one hour of the night does not make a day of drizzle.
        (51, 8, 73, "Mostly cloudy"),
        (85, 51, 90, "A chance of slight snow showers"),
        (61, 90, 95, "Slight rain at times"),
        (3, 0, 15, "Clear"),
        (0, 0, None, "Clear sky"),
        (45, 0, 50, "Fog at times"),
        (71, None, 80, "Slight snowfall"),
        (None, None, None, "Mostly dry"),
    ],
)
def test_a_day_is_not_named_after_its_worst_hour(code, chance, cloud, words: str) -> None:
    if code is None:
        assert day_condition(code, chance, cloud) == "Unknown"
    else:
        assert day_condition(code, chance, cloud) == words


def test_air_quality_bands() -> None:
    assert [aqi_band(value) for value in (50, 51, 101, 151, 201, 301)] == [
        "good",
        "moderate",
        "unhealthy for sensitive groups",
        "unhealthy",
        "very unhealthy",
        "hazardous",
    ]


FORECAST = {
    "current_units": {"time": "iso8601", "interval": "seconds", "temperature_2m": "°F",
                      "wind_speed_10m": "mp/h", "is_day": "", "weather_code": "wmo code"},
    "current": {"time": "2026-12-26T08:30", "interval": 900, "temperature_2m": 20.7,
                "wind_speed_10m": 7.2, "wind_direction_10m": 319, "is_day": 1,
                "weather_code": 0},
    "daily_units": {"time": "iso8601", "sunrise": "iso8601", "temperature_2m_max": "°F"},
    "daily": {
        "time": ["2026-12-26", "2026-12-27"],
        "weather_code": [51, 85],
        "temperature_2m_max": [35.2, 37.3],
        "sunrise": ["2026-12-26T07:52", "2026-12-27T07:52"],
        "precipitation_probability_max": [8, 51],
        "cloud_cover_mean": [73, 90],
        "uv_index_max": [2.75, 1.4],
        "wind_direction_10m_dominant": [350, 182],
    },
}  # fmt: skip
AIR = {
    "current": {"time": "2026-12-26T08:00", "us_aqi": 59, "pm2_5": 5.5, "ozone": 21.0},
    "hourly": {
        "time": ["2026-12-26T03:00", "2026-12-26T14:00", "2026-12-27T14:00"],
        "us_aqi": [180, 72, 104],
        "pm2_5": [91.0, 12.5, 31.0],
        "ozone": [10.0, 40.0, None],
    },
}


def _alert(event: str, severity: str, **more: Any) -> dict[str, Any]:
    return {
        "properties": {
            "event": event,
            "severity": severity,
            "status": "Actual",
            "messageType": "Alert",
            "ends": "2026-12-26T11:15:00-08:00",
            "description": "* WHAT...Flooding caused by excessive\nrainfall is expected.\n\n"
            "* WHERE...Napa County.",
        }
        | more
    }


def _weather_provider(**answers: Any) -> Provider:
    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(200, json={"results": answers.get("places", AURORAS[1:2])})
        body = {
            "api.open-meteo.com": answers.get("forecast", FORECAST),
            "air-quality-api.open-meteo.com": answers.get("air", AIR),
            "api.weather.gov": answers.get("alerts", {"features": []}),
        }[request.url.host]
        return body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)

    return provider


def test_weather_has_the_forecast_air_and_alerts(monkeypatch) -> None:
    alerts = {
        "features": [
            _alert("Special Weather Statement", "Moderate", ends=None, expires="2026-12-27"),
            _alert("Flood Warning", "Severe", onset="2026-12-26T09:00:00-08:00"),
            _alert("Flood Warning", "Severe"),
            _alert("Test Message", "Unknown", status="Test"),
            _alert("Flood Watch", "Moderate", messageType="Cancel"),
        ]
    }
    report = _get(
        monkeypatch, "/weather", _weather_provider(alerts=alerts), location="Aurora, Colorado"
    ).json()
    assert report["location"]["resolved_name"] == "Aurora, Colorado"
    assert report["current"]["condition"] == "Clear sky"
    assert "weather_code" not in report["current"]
    today, tomorrow = report["daily_forecast"]
    assert (today["day"], today["weekday"], today["condition"]) == (
        "today",
        "Saturday",
        "Mostly cloudy",
    )
    assert tomorrow["condition"] == "A chance of slight snow showers"
    assert today["sunrise"] == "2026-12-26T07:52"
    assert report["units"] == {
        "temperature_2m": "°F",
        "temperature_2m_max": "°F",
        "wind_speed_10m": "mph",
    }
    assert report["air_quality"]["now"]["pm2_5_micrograms_per_m3"] == 5.5
    # The small hours are over, so their smog is not what today still has in store. And
    # tomorrow has its own dust, so that nobody takes it from now.
    assert report["air_quality"]["by_day"] == [
        {
            "date": "2026-12-26",
            "weekday": "Saturday",
            "day": "today",
            "us_aqi": 72,
            "meaning": "moderate",
            "pm2_5_micrograms_per_m3": 12.5,
            "ozone_micrograms_per_m3": 40.0,
        },
        {
            "date": "2026-12-27",
            "weekday": "Sunday",
            "day": "tomorrow",
            "us_aqi": 104,
            "meaning": "unhealthy for sensitive groups",
            "pm2_5_micrograms_per_m3": 31.0,
            "ozone_micrograms_per_m3": None,
        },
    ]
    winds = [report["current"], today, tomorrow]
    assert [row["wind_from"] for row in winds] == ["northwest", "north", "south"]
    assert not any(key.startswith("wind_direction") for row in winds for key in row)
    assert [alert["event"] for alert in report["alerts"]["active"]] == [
        "Flood Warning",
        "Special Weather Statement",
    ]
    assert report["alerts"]["active"][0]["what"] == (
        "Flooding caused by excessive rainfall is expected."
    )
    assert report["alerts"]["active"][0]["from"] == "2026-12-26T09:00:00-08:00"
    assert report["alerts"]["active"][1]["until"] == "2026-12-27"
    forecast, air, alerts = report["sources"]
    # Any answer about the weather uses the forecast, and only some use the other two.
    assert forecast["about"] == []
    assert "AQI" in air["about"]
    assert "warning" in alerts["about"]


def test_weather_says_which_part_is_missing(monkeypatch) -> None:
    provider = _weather_provider(
        air=httpx.Response(503), alerts=httpx.Response(500, json={"detail": "down"})
    )
    report = _get(monkeypatch, "/weather", provider, location="Aurora, Colorado").json()
    assert report["daily_forecast"]
    assert report["air_quality"]["status"] == "unavailable"
    # An alert that could not be checked must never read as "no alerts".
    assert report["alerts"]["status"] == "unavailable"
    assert "National Weather Service" in report["alerts"]["note"]
    assert len(report["sources"]) == 1


def test_alerts_are_only_claimed_where_the_weather_service_covers(monkeypatch) -> None:
    provider = _weather_provider(places=PARISES, alerts=httpx.Response(500))
    report = _get(monkeypatch, "/weather", provider, location="Paris").json()
    assert report["alerts"]["status"] == "not covered"


def test_no_forecast_is_an_error_with_a_name(monkeypatch) -> None:
    provider = _weather_provider(forecast=httpx.Response(429))
    response = _get(monkeypatch, "/weather", provider, location="Aurora, Colorado")
    assert response.status_code == 502
    assert "Open-Meteo forecast" in response.json()["detail"]
    assert "limit" in response.json()["detail"]


# ---------- Wikipedia ----------

ARTICLE = (
    "RMS Titanic (; built 1911) was a British ocean liner that sank on 15 April 1912.\n\n\n"
    "== Background ==\nThe White Star Line ordered her.\n\n\n"
    "== Sinking ==\nShe hit an iceberg.\n\n\n=== Lifeboats ===\nThere were 20.\n\n\n"
    "== See also ==\n\n\n== References =="
)


def _wikipedia(*, pages: dict[str, Any], found: list[str], suggestion: str | None = None):
    asked: list[dict[str, str]] = []

    def provider(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        asked.append(params)
        if params.get("generator") == "search":
            listed = [] if suggestion and params["gsrsearch"] != suggestion else found
            return httpx.Response(
                200,
                json={
                    "query": {
                        # The order of the pages is not the order of the results.
                        "pages": [
                            {"title": title, "index": index, "description": f"about {title}"}
                            for index, title in reversed(list(enumerate(listed, 1)))
                        ]
                    }
                }
                if listed
                else {"batchcomplete": True},
            )
        if params.get("list") == "search":
            return httpx.Response(
                200, json={"query": {"searchinfo": {"suggestion": suggestion} if suggestion else {}}}
            )
        title = params["titles"]
        page = pages.get(title, {"title": title, "missing": True})
        return httpx.Response(200, json={"query": {"pages": [{"title": title} | page]}})

    return provider, asked


def test_an_article_by_its_name(monkeypatch) -> None:
    provider, _asked = _wikipedia(
        pages={"Titanic": {"extract": ARTICLE, "fullurl": "https://en.wikipedia.org/wiki/Titanic"}},
        found=["Titanic (1997 film)", "Titanic", "Sinking of the Titanic"],
    )
    article = _get(monkeypatch, "/wikipedia", provider, topic="Titanic").json()
    assert article["match"] == "exact title"
    assert article["introduction"] == (
        "RMS Titanic (built 1911) was a British ocean liner that sank on 15 April 1912."
    )
    assert article["sections"] == ["Background", "Sinking"]
    assert [other["title"] for other in article["other_articles"]] == [
        "Titanic (1997 film)",
        "Sinking of the Titanic",
    ]
    assert article["sources"] == [
        {
            "name": "Wikipedia: Titanic",
            "url": "https://en.wikipedia.org/wiki/Titanic",
            "about": ["Titanic"],
        }
    ]


def test_causes_are_found_under_another_name(monkeypatch) -> None:
    provider, _asked = _wikipedia(pages={"Titanic": {"extract": ARTICLE}}, found=[])
    article = _get(monkeypatch, "/wikipedia", provider, topic="Titanic", section="Causes").json()
    assert article["section"] == "Background"


def test_formulas_come_with_a_warning(monkeypatch) -> None:
    extract = "The roots of \u2060ax2+bx+c=0\u2060 are\nx=\u2212b\u00b1b2\u22124ac2a."
    provider, _asked = _wikipedia(pages={"Quadratic formula": {"extract": extract}}, found=[])
    article = _get(monkeypatch, "/wikipedia", provider, topic="Quadratic formula").json()
    assert article["introduction"].startswith("The roots of ax2+bx+c=0 are")
    assert "do not copy" in article["formulas"]


def test_one_section_with_its_parts(monkeypatch) -> None:
    provider, _asked = _wikipedia(pages={"Titanic": {"extract": ARTICLE}}, found=[])
    article = _get(monkeypatch, "/wikipedia", provider, topic="Titanic", section="sinking").json()
    assert article["section"] == "Sinking"
    assert article["text"] == "She hit an iceberg.\n\nLifeboats: There were 20."
    assert "introduction" not in article
    missing = _get(monkeypatch, "/wikipedia", provider, topic="Titanic", section="Music").json()
    assert "no section called Music" in missing["note"]
    assert missing["introduction"]


@pytest.mark.parametrize(
    ("words", "kept"),
    [
        ("college football bowl games December 26 2026", "college football bowl games 2026"),
        ("site:espn.com bowl schedule Dec 26, 2026 TV times", "bowl 2026"),
        ('"December 26, 2026" bowl games', "2026 bowl games"),
        ("2026-27 bowl schedule", "2026-27 bowl"),
        ("bowl games 2026-12-26", "bowl games 2026"),
        ("bowl games on 26th Dec. 2026, ESPN", "bowl games 2026"),
        # A number that is no day is part of the name.
        ("iPhone 18 release date", "iPhone 18 release"),
        # Nothing would be left of these.
        ("what is on today", "what is on today"),
        ('"The Who"', "The Who"),
    ],
)
def test_a_web_search_is_reworded_for_wikipedia(words: str, kept: str) -> None:
    assert lookups.key_words(words) == kept


def test_articles_for_a_web_search(monkeypatch) -> None:
    listed = {
        "bowl games 2026": ["2026 bowl games", "Bowl game"],
        "bowl games December 26 2026": ["Cactus Bowl", "2026 bowl games", "Mercury"],
    }

    def provider(request: httpx.Request) -> httpx.Response:
        titles = listed[request.url.params["gsrsearch"]]
        assert request.url.params["exintro"] == "1"
        pages = [
            {"title": title, "index": index, "extract": f"{title} is\n one. " * 60}
            | ({"pageprops": {"disambiguation": ""}} if title == "Mercury" else {})
            for index, title in enumerate(titles, 1)
        ]
        return httpx.Response(200, json={"query": {"pages": pages}})

    answer = _get(monkeypatch, "/wikipedia/search", provider, words="bowl games December 26 2026")
    articles = answer.json()["articles"]
    assert [article["title"] for article in articles] == [
        "2026 bowl games",
        "Cactus Bowl",
        "Bowl game",
    ]
    assert articles[0]["url"] == "https://en.wikipedia.org/wiki/2026_bowl_games"
    assert articles[0]["text"].startswith("2026 bowl games is one. ")
    assert len(articles[0]["text"]) <= lookups.MAX_ARTICLE_CHARS


def test_no_article_for_a_web_search(monkeypatch) -> None:
    def provider(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"batchcomplete": True})

    answer = _get(monkeypatch, "/wikipedia/search", provider, words="unclog a sink")
    assert answer.json() == {"articles": []}


@pytest.mark.parametrize("title_page", [None, {"extract": "Mercury may refer to:"}])
def test_a_name_without_an_article_of_its_own_uses_the_best_result(
    monkeypatch, title_page: dict | None
) -> None:
    pages: dict[str, Any] = {"Mercury (planet)": {"extract": "Mercury is a planet."}}
    if title_page:
        pages["Mercury"] = title_page | {"pageprops": {"disambiguation": ""}}
    provider, _asked = _wikipedia(pages=pages, found=["Mercury (planet)", "Mercury (element)"])
    article = _get(monkeypatch, "/wikipedia", provider, topic="Mercury").json()
    assert article["title"] == "Mercury (planet)"
    assert article["match"] == "closest search result"
    assert [other["title"] for other in article["other_articles"]] == ["Mercury (element)"]


def test_a_misspelled_name_is_corrected(monkeypatch) -> None:
    provider, _asked = _wikipedia(
        pages={"George Washington": {"extract": "George Washington was the first president."}},
        found=["George Washington"],
        suggestion="george washington",
    )
    article = _get(monkeypatch, "/wikipedia", provider, topic="georg washingtin").json()
    assert article["title"] == "George Washington"


def test_nothing_found_is_said_plainly(monkeypatch) -> None:
    provider, asked = _wikipedia(pages={}, found=[])
    response = _get(monkeypatch, "/wikipedia", provider, topic="zxqv|blorptang")
    assert response.status_code == 404
    assert "no article" in response.json()["detail"]
    # "|" would ask this API for two articles.
    assert all("|" not in params.get("titles", "") for params in asked)


def test_long_articles_fit_the_model(monkeypatch) -> None:
    long = "A sentence of the introduction. " * 400
    body = f"{long}\n\n== History ==\n{'What happened next. ' * 900}\n\n=== Early ===\nOld.\n"
    provider, _asked = _wikipedia(pages={"Long": {"extract": body}}, found=[])
    article = _get(monkeypatch, "/wikipedia", provider, topic="Long").json()
    assert len(article["introduction"]) <= 5_000
    assert article["introduction"].endswith(".")
    section = _get(monkeypatch, "/wikipedia", provider, topic="Long", section="History").json()
    assert len(section["text"]) <= 7_500
    assert section["parts_of_section"] == ["Early"]


def test_plain_text_articles_are_tidied() -> None:
    assert tidy_extract("Turing (; 23 June 1912 – 7 June 1954) was ( ) here , too.") == (
        "Turing (23 June 1912 – 7 June 1954) was here, too."
    )
    assert tidy_extract("Born [O.S. February 11, 1731] there") == (
        "Born [O.S. February 11, 1731] there"
    )
    assert split_article("Only an introduction.") == ("Only an introduction.", [])


# ---------- The smaller lookups ----------


def test_a_definition(monkeypatch) -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/phantasmic"):
            return httpx.Response(
                200,
                json={
                    "en": [
                        {
                            "partOfSpeech": "Adjective",
                            "definitions": [
                                {"definition": "<style>a{}</style>"},
                                {
                                    "definition": 'Like a <a href="/wiki/phantasm">phantasm</a>; '
                                    "unreal &amp; ghostly.",
                                    "examples": ["a <b>phantasmic</b> glow"],
                                },
                            ],
                        }
                    ],
                    "fr": [{"partOfSpeech": "Noun", "definitions": [{"definition": "no"}]}],
                },
            )
        return httpx.Response(404)

    entry = _get(monkeypatch, "/dictionary", provider, word="Phantasmic").json()
    assert entry["word"] == "phantasmic"
    assert entry["meanings"] == [
        {
            "part_of_speech": "adjective",
            "definitions": [
                {
                    "definition": "Like a phantasm; unreal & ghostly.",
                    "example": "a phantasmic glow",
                }
            ],
        }
    ]
    missing = _get(monkeypatch, "/dictionary", provider, word="asdfgh")
    assert missing.status_code == 404
    assert "no English entry for asdfgh" in missing.json()["detail"]


def test_events_on_a_day(monkeypatch) -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/onthisday/selected/07/20")
        return httpx.Response(
            200,
            json={
                "selected": [
                    {"year": 1969, "text": "Apollo 11 (lander pictured) lan\u00added on the Moon."},
                    {"year": 1776, "text": "Washington crossed the Delaware (painting shown)."},
                    {"year": -70, "text": "The siege went on."},
                    {"text": "No year."},
                ]
            },
        )

    day = _get(monkeypatch, "/on-this-day", provider, month=7, day=20).json()
    assert day["events"] == [
        {"year": "70 BC", "event": "The siege went on."},
        {"year": "1776", "event": "Washington crossed the Delaware."},
        {"year": "1969", "event": "Apollo 11 landed on the Moon."},
    ]
    assert day["sources"][0]["url"] == "https://en.wikipedia.org/wiki/July_20"
    assert _get(monkeypatch, "/on-this-day", provider, month=2, day=30).status_code == 404


def _quake(magnitude: float, kind: str = "earthquake") -> dict[str, Any]:
    moment = datetime(2026, 12, 11, 16, 21, tzinfo=UTC)
    return {
        "properties": {
            "mag": magnitude,
            "place": "5 km NE of Derby, Colorado",
            "time": int(moment.timestamp() * 1000),
            "type": kind,
        },
        "geometry": {"coordinates": [-104.87, 39.87, 5.0]},
    }


def test_earthquakes_near_a_town(monkeypatch) -> None:
    asked: dict[str, str] = {}

    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(200, json={"results": AURORAS[1:2]})
        asked.update(request.url.params)
        return httpx.Response(
            200, json={"features": [_quake(2.84), _quake(2.6, "quarry blast")]}
        )

    result = _get(monkeypatch, "/earthquakes", provider, place="Aurora, Colorado", days=2).json()
    assert result["earthquakes"] == [
        {
            "magnitude": 2.8,
            "where": "5 km NE of Derby, Colorado",
            "time": "Fri Dec 11, 2026, 09:21 AM MST",
            "from_the_place_asked_about": "10 miles (16 km) north of Aurora, Colorado",
        }
    ]
    assert result["covers"].startswith(
        "earthquakes of magnitude 1 and up, within 155 miles (250 km) of Aurora, Colorado, "
        "in the last 2 days (since "
    )
    assert "magnitude 1 and up" in result["note"]
    assert (asked["minmagnitude"], asked["orderby"], asked["maxradiuskm"]) == ("1.0", "time", "250")
    started = datetime.fromisoformat(asked["starttime"]).replace(tzinfo=UTC)
    assert abs(datetime.now(UTC) - timedelta(days=2) - started) < timedelta(minutes=5)


@pytest.mark.parametrize(
    ("latitude", "longitude", "words"),
    [
        (41.1, -104.8, "north"),
        (40.4, -103.9, "northeast"),
        (39.7, -103.5, "east"),
        (39.0, -104.0, "southeast"),
        (38.5, -104.8, "south"),
        (39.0, -105.6, "southwest"),
        (39.7, -106.1, "west"),
        (40.4, -105.7, "northwest"),
    ],
)
def test_which_way_a_quake_was(latitude: float, longitude: float, words: str) -> None:
    town = Place("Aurora, Colorado", 39.73, -104.83, "America/Denver", "us")
    assert f" km) {words} of Aurora, Colorado" in away_from(town, latitude, longitude)


def test_a_quake_next_door() -> None:
    town = Place("Aurora, Colorado", 39.73, -104.83, "America/Denver", "us")
    assert away_from(town, 39.731, -104.831) == "less than a mile from Aurora, Colorado"
    assert away_from(town, 39.743, -104.83) == "1 mile (1 km) north of Aurora, Colorado"


def test_no_earthquakes_is_not_none_at_all(monkeypatch) -> None:
    def provider(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"features": []})

    result = _get(monkeypatch, "/earthquakes", provider, minimum_magnitude=6.5, days=1).json()
    assert result["covers"].startswith(
        "earthquakes of magnitude 6.5 and up, worldwide, in the last 24 hours (since "
    )
    assert "lists none" in result["note"] and "Smaller ones are not listed" in result["note"]


def test_earthquakes_worldwide(monkeypatch) -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.params["orderby"] == "magnitude"
        assert "latitude" not in request.url.params
        return httpx.Response(200, json={"features": [_quake(5.8)] * 20})

    result = _get(monkeypatch, "/earthquakes", provider, near_time_zone="America/Denver").json()
    assert "worldwide, in the last 7 days" in result["covers"]
    assert result["earthquakes"][0]["time"].endswith("MST")
    assert "not a full count" in result["note"]


def test_books(monkeypatch) -> None:
    def provider(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "docs": [
                    {"title": "The Hobbit", "author_name": ["Jude Fisher"], "edition_count": 7},
                    {"title": "The History of the Hobbit", "author_name": ["John Rateliff"],
                     "edition_count": 900},
                    {"title": "The Hobbit", "author_name": ["J.R.R. Tolkien"],
                     "edition_count": 483, "first_publish_year": 1937},
                    {"title": "Hobbit", "author_name": ["Artist", "J.R.R. Tolkien"],
                     "edition_count": 1},
                ]
            },
        )  # fmt: skip

    books = _get(monkeypatch, "/books", provider, title="the hobbit").json()["books"]
    assert books[0] == {"title": "The Hobbit", "authors": ["J.R.R. Tolkien"], "editions": 483}
    assert [book["title"] for book in books] == [
        "The Hobbit",
        "The Hobbit",
        "Hobbit",
        "The History of the Hobbit",
    ]
    # A search by author also returns books that are listed under other people.
    by_author = _get(monkeypatch, "/books", provider, author="Tolkien").json()["books"]
    assert {book["authors"][0] for book in by_author} == {"J.R.R. Tolkien"}
    assert _get(monkeypatch, "/books", provider).status_code == 422


def test_an_exchange_rate(monkeypatch) -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.params["symbols"] == "XYZ":
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(
            200,
            json={"amount": 1.0, "base": "USD", "date": "2026-12-24", "rates": {"EUR": 0.93502}},
        )

    rate = _get(monkeypatch, "/exchange-rate", provider, base="USD", quote="EUR").json()
    assert (rate["rate"], rate["published"]) == (0.93502, "2026-12-24")
    unknown = _get(monkeypatch, "/exchange-rate", provider, base="USD", quote="XYZ")
    assert unknown.status_code == 404
    assert "no rate between USD and XYZ" in unknown.json()["detail"]


def _model(model_id: str, task: str | None, score: float | None, **more: Any) -> dict[str, Any]:
    return {
        "id": model_id,
        "pipeline_tag": task,
        "trendingScore": score,
        "createdAt": "2026-12-03T10:00:00.000Z",
        "lastModified": "2026-12-08T10:00:00.000Z",
        "downloads": 552_260,
        "likes": 11_773,
        "tags": ["license:apache-2.0"],
    } | more


# Two real lists of December 26, 2026, cut down.
TEXT_MODELS = [
    _model("zai-org/GLM-5.4", "text-generation", 788, createdAt="2026-12-01T00:00:00.000Z"),
    _model("Loyal/loyal-6gb", "text-generation", 293,
           tags=["gguf", "base_model:Qwen/Q", "base_model:quantized:Qwen/Q"]),
    _model("meta-llama/Meta-Llama-3-8B-Instruct", "text-generation", 128, gated="manual",
           createdAt="2024-04-17T00:00:00.000Z", downloads=9_000_000,
           safetensors={"parameters": {"BF16": 8_030_261_248}, "total": 8_030_261_248}),
]  # fmt: skip
IMAGE_TEXT_MODELS = [
    _model("Qwen/Qwen4-35B-A3B", "image-text-to-text", 672.4, safetensors={"total": 35_951_822_704}),
    _model("example/small", "image-text-to-text", 95.19999999999999,
           safetensors={"total": 4_540_000_000}),
]  # fmt: skip


def _hub(request: httpx.Request) -> httpx.Response:
    params = request.url.params
    assert "createdAt" in params.get_list("expand[]")
    if params["filter"] == "gguf":
        speech = _model("example/speech", "text-to-speech", 217, tags=["gguf"])
        return httpx.Response(200, json=[speech, TEXT_MODELS[1]])
    listed = TEXT_MODELS if params["filter"] == "text-generation" else IMAGE_TEXT_MODELS
    wanted = params.get("search", "").casefold()
    return httpx.Response(200, json=[row for row in listed if wanted in row["id"].casefold()])


def _models(monkeypatch, **params: Any) -> tuple[list[str], dict[str, Any]]:
    result = _get(monkeypatch, "/huggingface/models", _hub, **params).json()
    return [model["model_id"] for model in result["models"]], result


def test_trending_models_come_with_their_dates(monkeypatch) -> None:
    names, result = _models(monkeypatch, limit=3)
    # Both kinds of chat model in one ranking, without the repacked copy.
    assert names == ["zai-org/GLM-5.4", "Qwen/Qwen4-35B-A3B", "meta-llama/Meta-Llama-3-8B-Instruct"]
    assert result["models"][1] == {
        "model_id": "Qwen/Qwen4-35B-A3B",
        "url": "https://huggingface.co/Qwen/Qwen4-35B-A3B",
        "released": "2026-12-03",
        "updated": "2026-12-08",
        # What its name says, not the 36 billion that are stored.
        "parameters": "35B",
        "reads": "text and images",
        "downloads_last_30_days": 552_260,
        "likes": 11_773,
        # The Hub sends fractions, which once turned every trending search into an error.
        "trending_score": 672,
        "license": "apache-2.0",
    }
    assert result["models"][0].get("parameters") is None
    assert result["models"][2]["needs_approval_to_download"] is True
    assert "copies of the same models are left out" in result["note"]
    assert result["sources"] == [{"name": "Hugging Face", "url": "https://huggingface.co/models"}]


@pytest.mark.parametrize(
    ("sort_by", "first"),
    [("downloads", "meta-llama/Meta-Llama-3-8B-Instruct"), ("newest", "Qwen/Qwen4-35B-A3B")],
)
def test_other_rankings_of_models(monkeypatch, sort_by: str, first: str) -> None:
    assert _models(monkeypatch, sort_by=sort_by)[0][0] == first


@pytest.mark.parametrize("query", ["text-generation", "instruct", "best open-weight LLMs 2026"])
def test_a_query_that_names_no_model_gives_the_overall_list(monkeypatch, query: str) -> None:
    names, result = _models(monkeypatch, query=query)
    assert names[:2] == ["zai-org/GLM-5.4", "Qwen/Qwen4-35B-A3B"]
    assert f"'{query}' was left out" in result["note"]


def test_a_model_search_by_name(monkeypatch) -> None:
    small = _models(monkeypatch, query="small")[1]["models"][0]
    assert (small["parameters"], small["trending_score"]) == ("4.5B", 95)
    names, result = _models(monkeypatch, query="best Qwen models")
    assert names == ["Qwen/Qwen4-35B-A3B"]
    assert "looked for 'Qwen' instead of 'best Qwen models'" in result["note"]
    # A copy that is asked for by its own name is what was wanted.
    assert _models(monkeypatch, query="loyal")[0] == ["Loyal/loyal-6gb"]
    unknown = _get(monkeypatch, "/huggingface/models", _hub, query="nosuchmodel")
    assert unknown.status_code == 404
    assert "'nosuchmodel' in its name" in unknown.json()["detail"]


def test_gguf_files_keep_the_copies(monkeypatch) -> None:
    names, result = _models(monkeypatch, query="GGUF")
    assert names == ["Loyal/loyal-6gb"]
    assert result["models"][0]["repacked_from"] == "Qwen/Q"
    assert result["models"][0]["runs_in_llama_cpp"] is True
    assert _models(monkeypatch, require_gguf=True)[0] == names


# ---------- Every provider ----------


def test_a_dropped_connection_gets_one_more_try(monkeypatch) -> None:
    attempts = 0

    def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("reset")
        return httpx.Response(200, json={"results": AURORAS})

    assert _get(monkeypatch, "/place", provider, name="Aurora").status_code == 200
    assert attempts == 2


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (httpx.Response(403, text="no"), "refused or failed"),
        (httpx.Response(302, headers={"location": "http://127.0.0.1/"}), "refused or failed"),
        (httpx.Response(200, content=b"<html>"), "could not be read"),
        (
            httpx.Response(200, content=b'"' + b"x" * (upstream.MAX_UPSTREAM_BYTES + 1) + b'"'),
            "could not be read",
        ),
    ],
)
def test_provider_failures_name_the_provider(
    monkeypatch, answer: httpx.Response, detail: str
) -> None:
    response = _get(monkeypatch, "/dictionary", lambda _request: answer, word="word")
    assert response.status_code == 502
    assert response.json()["detail"].startswith("Wiktionary")
    assert detail in response.json()["detail"]
