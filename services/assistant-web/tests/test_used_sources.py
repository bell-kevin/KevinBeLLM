# SPDX-License-Identifier: AGPL-3.0-or-later
"""The list under an answer holds the pages it used, and no others."""

from __future__ import annotations

from app.used_sources import used_sources


def _result(title: str, url: str, text: str = "") -> dict[str, str]:
    return {"title": title, "url": url, "text": text}


def _titles(*arguments) -> list[str]:
    return [source["title"] for source in used_sources(*arguments)]


TV_NEWS = [
    _result(f"Morning News at {hour}", f"https://tv.example.com/watch?v={hour}") for hour in range(14)
]
WIKIPEDIA = {
    "title": "Wikipedia: American Civil War",
    "url": "https://en.wikipedia.org/wiki/American_Civil_War",
    "about": ("American Civil War",),
}
SURRENDER = {
    "title": "Wikipedia: Battle of Appomattox Court House",
    "url": "https://en.wikipedia.org/wiki/Battle_of_Appomattox_Court_House",
    "about": ("Battle of Appomattox Court House",),
}
FORECAST = {"title": "Weather for Aurora, Colorado", "url": "https://open-meteo.com/"}
ALERTS = {
    "title": "Weather alerts",
    "url": "https://www.weather.gov/",
    "about": ("alert", "alerts", "warning"),
}


def test_a_news_answer_lists_only_the_pages_it_links() -> None:
    # The pages that the answer links were found last, after 14 others.
    found = [
        *TV_NEWS,
        _result("Harbor bridge reopens", "https://paper.example.com/2026/12/26/bridge/"),
        _result("Storm heads east", "https://www.news.example.org/storm?ocid=feed&cvid=1"),
        _result("A third story", "https://third.example.net/story"),
    ]
    answer = (
        "- A storm is heading east ([News](https://www.news.example.org/storm)).\n"
        "- The bridge reopened (https://paper.example.com/2026/12/26/bridge).\n"
        "- [Also the storm](https://news.example.org/storm?ocid=feed&cvid=1)."
    )
    assert used_sources(answer, [], found) == [
        {"title": "Storm heads east", "url": "https://www.news.example.org/storm?ocid=feed&cvid=1"},
        {"title": "Harbor bridge reopens", "url": "https://paper.example.com/2026/12/26/bridge/"},
    ]


def test_a_link_that_no_lookup_gave_is_not_a_source() -> None:
    found = [_result("Morning News", "https://tv.example.com/watch?v=1")]
    answer = "See [this](https://tv.example.com/watch?v=2) and https://made-up.example.com/."
    assert used_sources(answer, [], found) == []


def test_an_answer_without_links_still_names_its_lookups() -> None:
    answer = "The American Civil War ended after the surrender at Appomattox Court House in 1865."
    assert _titles(answer, [WIKIPEDIA, SURRENDER], []) == [
        "Wikipedia: American Civil War",
        "Wikipedia: Battle of Appomattox Court House",
    ]
    # Also when it has none of their words.
    assert _titles("In 1865.", [WIKIPEDIA], TV_NEWS) == ["Wikipedia: American Civil War"]


def test_a_lookup_about_something_else_is_left_out() -> None:
    ship = {
        "title": "Wikipedia: Titanic",
        "url": "https://en.wikipedia.org/wiki/Titanic",
        "about": ("Titanic",),
    }
    assert _titles("The Civil War ended in 1865.", [ship, WIKIPEDIA], []) == [
        "Wikipedia: American Civil War"
    ]


def test_a_forecast_is_always_named_and_its_alerts_only_when_mentioned() -> None:
    assert _titles("It is 41°F and clear.", [FORECAST, ALERTS], []) == [
        "Weather for Aurora, Colorado"
    ]
    assert _titles("41°F, with a Wind Warning.", [FORECAST, ALERTS], []) == [
        "Weather for Aurora, Colorado",
        "Weather alerts",
    ]


def test_an_unlinked_answer_from_a_search_names_the_closest_results() -> None:
    found = [
        *TV_NEWS,
        _result(
            "Council approves library",
            "https://paper.example.com/library",
            "The council approved a new library downtown on Tuesday.",
        ),
    ]
    answer = "The council approved a new library, which opens downtown next year."
    assert _titles(answer, [], found) == ["Council approves library"]
    assert used_sources("I could not find anything about that.", [], found) == []


def test_one_page_is_listed_once_and_the_list_stays_short() -> None:
    opened = {
        "title": "The bridge story",
        "url": "https://paper.example.com/bridge",
        "about": ("The bridge story",),
    }
    found = [_result("Bridge", "http://www.paper.example.com/bridge/")]
    answer = "It reopened (https://paper.example.com/bridge)."
    assert _titles(answer, [opened], found) == ["The bridge story"]

    many = [_result(f"Story {n}", f"https://paper.example.com/{n}") for n in range(40)]
    answer = " ".join(page["url"] for page in many)
    assert _titles(answer, [], many) == [f"Story {n}" for n in range(20)]


CITY = {
    "title": "Wikipedia: Aurora, Colorado",
    "url": "https://en.wikipedia.org/wiki/Aurora,_Colorado",
    "about": ("Aurora, Colorado",),
    "text": "Aurora is a home rule city in Colorado. The population was 386,261 at the census.",
}


def test_the_article_about_a_town_is_no_source_for_its_weather() -> None:
    weather = "Tomorrow in Aurora, Colorado: partly cloudy, with a high of 38°F and light wind."
    assert _titles(weather, [FORECAST, CITY], []) == ["Weather for Aurora, Colorado"]
    # It is one when the answer says something from it, or links it.
    more = "Aurora, Colorado has a population of 386,261 by the census. It will be 38°F there."
    both = ["Weather for Aurora, Colorado", "Wikipedia: Aurora, Colorado"]
    assert _titles(more, [FORECAST, CITY], []) == both
    linked = f"{weather} ([the city]({CITY['url']}))"
    assert sorted(_titles(linked, [FORECAST, CITY], [])) == both
    # An answer from articles alone names them as before, however short it is.
    assert _titles("That is Aurora, Colorado.", [CITY], []) == ["Wikipedia: Aurora, Colorado"]
