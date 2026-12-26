# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reference lookups: Wikipedia, dictionary, history, earthquakes, books, and rates.

Each function returns plain data plus the page that a reader can open to check it.
Everything returned is external text: data for the assistant, never instructions.
"""

from __future__ import annotations

import asyncio
import html
import math
import re
from datetime import UTC, date, datetime, timedelta
from itertools import zip_longest
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from .places import Place, compass_point
from .upstream import get_json


WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
MAX_INTRODUCTION_CHARS = 5_000
MAX_SECTION_CHARS = 7_500
MAX_SECTION_NAMES = 60
MAX_ARTICLES = 4
MAX_ARTICLE_CHARS = 500

MONTHS = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)  # fmt: skip


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=404, detail=detail)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


# Soft hyphens and joiners: invisible to a reader, noise to a model.
_INVISIBLE = re.compile("[\u00ad\u200b\u2060\ufeff]")


def _text(value: Any) -> str:
    return " ".join(_INVISIBLE.sub("", value).split()) if isinstance(value, str) else ""


def _strings(value: Any) -> list[str]:
    return [_text(item) for item in value if _text(item)] if isinstance(value, list) else []


def _shorten(text: str, maximum: int) -> str:
    """Cut at the end of a sentence where one ends in the last third."""
    if len(text) <= maximum:
        return text
    cut = text[:maximum]
    end = max(cut.rfind(mark) for mark in (". ", ".\n", "? ", "! "))
    if end >= maximum * 2 // 3:
        return cut[: end + 1]
    return cut.rsplit(" ", 1)[0] + " …"


# ---------- Wikipedia ----------

_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$", re.MULTILINE)
# These hold links and notes, which the plain-text article leaves empty.
_EMPTY_SECTIONS = frozenset(
    {
        "see also", "references", "notes", "citations", "sources", "external links",
        "further reading", "bibliography", "footnotes", "explanatory notes",
        "general and cited references", "works cited", "general references",
    }
)  # fmt: skip


def tidy_extract(text: str) -> str:
    """Remove what plain text leaves behind where a pronunciation or note was.

    "Alan Turing (; 23 June 1912" becomes "Alan Turing (23 June 1912". Brackets with
    words in them stay as they are.
    """
    text = _INVISIBLE.sub("", text)
    text = re.sub(r"\(\s*(?:[;,]\s*)+", "(", text)
    text = re.sub(r"(?:\s*[;,])+\s*\)", ")", text)
    text = re.sub(r"[ \t]*\(\s*\)|[ \t]*\[\s*\]", "", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"[ \t]+([,.;:])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def split_article(extract: str) -> tuple[str, list[tuple[int, str, str]]]:
    """Return the introduction and every (level, heading, text) in order."""
    headings = list(_HEADING.finditer(extract))
    introduction = extract[: headings[0].start()] if headings else extract
    sections: list[tuple[int, str, str]] = []
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(extract)
        sections.append(
            (
                len(heading.group(1)),
                _text(heading.group(2)),
                tidy_extract(extract[heading.end() : end]),
            )
        )
    return tidy_extract(introduction), sections


def pick_section(
    sections: list[tuple[int, str, str]], wanted: str
) -> tuple[str, str, list[str]] | None:
    """Find a section by name and return its text together with its own parts."""
    asked = wanted.casefold().strip(" .=")
    tests = [
        lambda name: name == asked,
        lambda name: name.startswith(asked),
        lambda name: asked in name,
        lambda name: name in asked and len(name) > 3,
    ]
    if re.search(r"\bcauses?\b", asked):
        # Many articles tell what caused an event under one of these names.
        tests += [lambda name: name.startswith("origin"), lambda name: name == "background"]
    for test in tests:
        for index, (level, name, text) in enumerate(sections):
            if not test(name.casefold()):
                continue
            pieces = [text] if text else []
            parts: list[str] = []
            for part_level, part_name, part_text in sections[index + 1 :]:
                if part_level <= level:
                    break
                parts.append(part_name)
                if part_text:
                    pieces.append(f"{part_name}: {part_text}")
            if pieces:
                return name, "\n\n".join(pieces), parts
    return None


def _is_disambiguation(page: dict[str, Any]) -> bool:
    return "disambiguation" in _dict(page.get("pageprops"))


async def _article(client: httpx.AsyncClient, title: str) -> dict[str, Any] | None:
    # "|" separates titles in this API and the others can never be in one.
    title = re.sub(r"[|#<>\[\]{}]+", " ", title).strip()
    if not title:
        return None
    payload = await get_json(
        client,
        WIKIPEDIA_API,
        {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "prop": "extracts|info|pageprops|description",
            "inprop": "url",
            "ppprop": "disambiguation",
            "explaintext": 1,
            "exsectionformat": "wiki",
            "redirects": 1,
            "titles": title,
        },
        provider="Wikipedia",
    )
    pages = _dicts(_dict(_dict(payload).get("query")).get("pages"))
    page = pages[0] if pages else {}
    if page.get("missing") or page.get("invalid") or not _text(page.get("extract")):
        return None
    return page


async def _search_articles(
    client: httpx.AsyncClient, words: str, *, introductions: bool = False
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "action": "query",
        "format": "json",
        "formatversion": 2,
        "generator": "search",
        "gsrsearch": words,
        "gsrlimit": 6,
        "prop": "description|pageprops",
        "ppprop": "disambiguation",
        "redirects": 1,
    }
    if introductions:
        params |= {
            "prop": "description|pageprops|info|extracts",
            "inprop": "url",
            "exintro": 1,
            "explaintext": 1,
            "exlimit": 6,
        }
    payload = await get_json(client, WIKIPEDIA_API, params, provider="Wikipedia")
    pages = _dicts(_dict(_dict(payload).get("query")).get("pages"))
    pages.sort(key=lambda page: page.get("index") if isinstance(page.get("index"), int) else 99)
    return [page for page in pages if not _is_disambiguation(page) and _text(page.get("title"))]


async def _spelling(client: httpx.AsyncClient, words: str) -> str | None:
    """Wikipedia's own correction for a search with no results."""
    payload = await get_json(
        client,
        WIKIPEDIA_API,
        {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "list": "search",
            "srsearch": words,
            "srlimit": 1,
            "srprop": "",
            "srinfo": "suggestion",
        },
        provider="Wikipedia",
    )
    suggestion = _dict(_dict(_dict(payload).get("query")).get("searchinfo")).get("suggestion")
    return suggestion if isinstance(suggestion, str) and suggestion else None


async def wikipedia(
    client: httpx.AsyncClient, topic: str, section: str | None = None
) -> dict[str, Any]:
    # An article with exactly this name comes first, so "Abraham Lincoln" is the
    # president and not a film that a search might rank above him.
    page, found = await asyncio.gather(_article(client, topic), _search_articles(client, topic))
    match = "exact title"
    if page is None or _is_disambiguation(page):
        match = "closest search result"
        if not found:
            corrected = await _spelling(client, topic)
            found = await _search_articles(client, corrected) if corrected else []
        # A name with several meanings: its own page only lists them.
        page = await _article(client, found[0]["title"]) if found else None
    if page is None:
        raise _not_found(f"Wikipedia has no article that matches {topic}")

    title = _text(page.get("title"))
    extract = str(page.get("extract"))
    introduction, sections = split_article(extract)
    names = [
        name
        for level, name, _body in sections
        if level == 2 and name.casefold() not in _EMPTY_SECTIONS
    ]
    result: dict[str, Any] = {
        "title": title,
        "description": _text(page.get("description")) or None,
        "url": page.get("fullurl")
        or f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
        "match": match,
    }
    picked = pick_section(sections, section) if section else None
    if picked:
        name, body, parts = picked
        result["section"] = name
        result["text"] = _shorten(body, MAX_SECTION_CHARS)
        if len(body) > MAX_SECTION_CHARS:
            result["shortened"] = "This is the start of the section. Ask for one of its parts."
            result["parts_of_section"] = parts[:MAX_SECTION_NAMES]
    else:
        if section:
            result["note"] = f"There is no section called {section}. This is the introduction."
        result["introduction"] = _shorten(introduction, MAX_INTRODUCTION_CHARS)
        result["other_articles"] = [
            {"title": _text(other.get("title")), "about": _text(other.get("description")) or None}
            for other in found
            if _text(other.get("title")) != title
        ][:4]
    result["sections"] = names[:MAX_SECTION_NAMES]
    if "\u2060" in extract:
        # Word joiners mark where a formula was. Its fractions and powers are gone.
        result["formulas"] = "Formulas lost their layout in this text, so do not copy them."
    # "Mercury (planet)" is only Mercury in an answer about it.
    name = re.sub(r"\s+\([^()]*\)$", "", title)
    result["sources"] = [{"name": f"Wikipedia: {title}", "url": result["url"], "about": [name]}]
    return result


# What a web search has and an article seldom does: Wikipedia wants every word to match.
_SEARCH_OPERATOR = re.compile(r"(?i)\b(?:site|inurl|intitle|filetype|before|after):\S+")
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_CALENDAR_DAY = re.compile(rf"(?i)\b(?:{_MONTH}\s+{_DAY}|{_DAY}\s+{_MONTH})(?!\w)")
_NUMERIC_DAY = re.compile(r"\b(?:(\d{4})-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/(\d{4}))\b")
_WORDS_LEFT_OUT = frozenset(
    (
        "a an and are at be been by can did do does for from has have how in is it its me my of "
        "on or that the there these this those to was were what when where which who whom why "
        "will with you your now today tonight tomorrow yesterday current currently latest "
        "recent live next upcoming last night date dates time times schedule schedules location "
        "venue start starts begin begins kickoff tv channel channels espn abc cbs nbc watch "
        "update updates news online website official monday tuesday wednesday thursday friday "
        "saturday sunday january february march april may june july august september october "
        "november december"
    ).split()
)


def key_words(words: str) -> str:
    """What a web search is about, without its day, its operators, and its small words."""
    plain = _SEARCH_OPERATOR.sub(" ", words)
    dayless = _NUMERIC_DAY.sub(lambda day: day[1] or day[2], _CALENDAR_DAY.sub(" ", plain))
    kept = [
        word
        for word in re.findall(r"[^\s,;:?!()\"\u201c\u201d]+", dayless)
        if word.casefold() not in _WORDS_LEFT_OUT
    ]
    return " ".join(kept) or " ".join(plain.replace('"', " ").split())


async def wikipedia_search(client: httpx.AsyncClient, words: str) -> dict[str, Any]:
    """The articles that fit the words of a web search, the best first."""
    wordings = dict.fromkeys(wording for wording in (key_words(words), words) if wording)
    lists = await asyncio.gather(
        *(_search_articles(client, wording, introductions=True) for wording in wordings)
    )
    # The first of each list, then the second of each.
    ranked = [page for places in zip_longest(*lists) for page in places if page]
    articles: dict[str, dict[str, Any]] = {}
    for page in ranked:
        title = _text(page.get("title"))
        articles.setdefault(
            title,
            {
                "title": title,
                "url": page.get("fullurl")
                or f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                "text": _shorten(_text(page.get("extract")), MAX_ARTICLE_CHARS)
                or _text(page.get("description")),
            },
        )
    return {"articles": list(articles.values())[:MAX_ARTICLES]}


# ---------- Dictionary ----------


def _plain(markup: str) -> str:
    markup = re.sub(r"<style\b.*?</style>", "", markup, flags=re.DOTALL | re.IGNORECASE)
    return _text(html.unescape(re.sub(r"<[^>]*>", "", markup)))


def _meanings(payload: Any) -> list[dict[str, Any]]:
    meanings: list[dict[str, Any]] = []
    for entry in _dicts(_dict(payload).get("en")):
        definitions: list[dict[str, str]] = []
        for item in _dicts(entry.get("definitions")):
            text = _plain(str(item.get("definition") or ""))
            if not text:
                continue
            definition = {"definition": _shorten(text, 500)}
            examples = [_plain(example) for example in _strings(item.get("examples"))]
            if examples and examples[0]:
                definition["example"] = _shorten(examples[0], 300)
            definitions.append(definition)
            if len(definitions) == 5:
                break
        if definitions:
            meanings.append(
                {
                    "part_of_speech": _text(entry.get("partOfSpeech")).casefold() or None,
                    "definitions": definitions,
                }
            )
    return meanings[:6]


async def dictionary(client: httpx.AsyncClient, word: str) -> dict[str, Any]:
    word = _text(word)
    # Entries are case-sensitive, so a word typed with a capital is tried without it too.
    for entry in dict.fromkeys((word.casefold(), word, word.capitalize())):
        name = quote(entry.replace(" ", "_"), safe="")
        payload = await get_json(
            client,
            f"https://en.wiktionary.org/api/rest_v1/page/definition/{name}",
            provider="Wiktionary",
            missing=True,
        )
        if meanings := _meanings(payload):
            return {
                "word": entry,
                "meanings": meanings,
                "sources": [
                    {
                        "name": f"Wiktionary: {entry}",
                        "url": f"https://en.wiktionary.org/wiki/{name}",
                    }
                ],
            }
    raise _not_found(f"Wiktionary has no English entry for {word}. Check the spelling")


# ---------- On this day ----------

_PHOTO_NOTE = re.compile(
    r"\s*\((?:[^()]*?[\s,])?(?:pictured|shown)(?:[\s,][^()]*)?\)", re.IGNORECASE
)


async def on_this_day(client: httpx.AsyncClient, month: int, day: int) -> dict[str, Any]:
    try:
        # A leap year, so that February 29 is a day.
        date(2024, month, day)
    except ValueError as exc:
        raise _not_found(f"{MONTHS[month - 1]} has no day {day}") from exc
    payload = await get_json(
        client,
        f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/selected/{month:02d}/{day:02d}",
        provider="Wikipedia",
    )
    events = []
    for item in _dicts(_dict(payload).get("selected")):
        year, text = item.get("year"), _text(item.get("text"))
        if isinstance(year, int) and not isinstance(year, bool) and text:
            # Notes about a photo mean nothing without the photo.
            text = re.sub(r"\s+([.,;:])", r"\1", _PHOTO_NOTE.sub("", text))
            events.append((year, text[:500]))
    if not events:
        raise _not_found("Wikipedia lists no events for that day")
    events.sort()
    name = f"{MONTHS[month - 1]} {day}"
    return {
        "day": name,
        "events": [
            {"year": f"{-year} BC" if year < 0 else str(year), "event": text}
            for year, text in events[:20]
        ],
        "sources": [
            {
                "name": f"Wikipedia: {name}",
                "url": f"https://en.wikipedia.org/wiki/{MONTHS[month - 1]}_{day}",
            }
        ],
    }


# ---------- Earthquakes ----------

QUAKE_RADIUS_KM = 250
QUAKE_LIMIT = 20


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a = (
        math.sin(math.radians(lat2 - lat1) / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 6371 * 2 * math.asin(math.sqrt(min(1.0, a)))


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """The compass direction, in degrees, in which the second point lies from the first."""
    lat1, lat2, east = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return math.degrees(
        math.atan2(
            math.sin(east) * math.cos(lat2),
            math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(east),
        )
    )


def away_from(place: Place, latitude: float, longitude: float) -> str:
    """Like "97 miles (156 km) north of Aurora, Colorado"."""
    km = distance_km(place.latitude, place.longitude, latitude, longitude)
    miles = round(km * 0.621371)
    if miles < 1:
        return f"less than a mile from {place.name}"
    toward = compass_point(bearing(place.latitude, place.longitude, latitude, longitude))
    unit = "mile" if miles == 1 else "miles"
    return f"{miles} {unit} ({round(km)} km) {toward} of {place.name}"


def default_magnitude(*, near_place: bool, days: int) -> float:
    if near_place:
        return 1.0 if days <= 2 else 2.5 if days <= 30 else 3.5
    return 4.5 if days <= 1 else 5.0 if days <= 7 else 6.0


async def earthquakes(
    client: httpx.AsyncClient,
    place: Place | None,
    days: int | None,
    minimum_magnitude: float | None,
    time_zone: str | None,
) -> dict[str, Any]:
    days = days or (30 if place else 7)
    minimum = (
        minimum_magnitude
        if minimum_magnitude is not None
        else default_magnitude(near_place=place is not None, days=days)
    )
    start = datetime.now(UTC) - timedelta(days=days)
    params: dict[str, Any] = {
        "format": "geojson",
        "limit": QUAKE_LIMIT,
        "starttime": start.strftime("%Y-%m-%dT%H:%M:%S"),
        "minmagnitude": minimum,
        # Near a town the newest matter most; worldwide the largest do.
        "orderby": "time" if place else "magnitude",
    }
    if place:
        params |= {
            "latitude": round(place.latitude, 4),
            "longitude": round(place.longitude, 4),
            "maxradiuskm": QUAKE_RADIUS_KM,
        }
    payload = await get_json(
        client,
        "https://earthquake.usgs.gov/fdsnws/event/1/query",
        params,
        provider="The US Geological Survey",
        timeout=12.0,
    )
    try:
        zone = ZoneInfo((place.time_zone if place else None) or time_zone or "UTC")
    except (KeyError, ValueError, OSError):
        zone = ZoneInfo("UTC")
    quakes = []
    for feature in _dicts(_dict(payload).get("features")):
        details = _dict(feature.get("properties"))
        magnitude, moment = details.get("mag"), details.get("time")
        # The catalog also lists quarry blasts and explosions.
        if (
            details.get("type") != "earthquake"
            or not isinstance(magnitude, int | float)
            or not isinstance(moment, int | float)
        ):
            continue
        row: dict[str, Any] = {
            "magnitude": round(magnitude, 1),
            "where": _text(details.get("place")) or "location not given",
            "time": datetime.fromtimestamp(moment / 1000, zone).strftime(
                "%a %b %d, %Y, %I:%M %p %Z"
            ),
        }
        point = _dict(feature.get("geometry")).get("coordinates")
        if place and isinstance(point, list) and len(point) >= 2:
            # The USGS names a place near the quake, so "SW" in it says nothing about the
            # direction from the town that was asked about.
            row["from_the_place_asked_about"] = away_from(place, point[1], point[0])
        quakes.append(row)
    area = f"within 155 miles ({QUAKE_RADIUS_KM} km) of {place.name}" if place else "worldwide"
    period = "24 hours" if days == 1 else f"{days} days"
    since = start.astimezone(zone)
    result: dict[str, Any] = {
        "covers": (
            f"earthquakes of magnitude {minimum:g} and up, {area}, in the last {period} "
            f"(since {since:%B} {since.day}, {since.year})"
        ),
        "order": "newest first" if place else "largest first",
        "earthquakes": quakes,
    }
    notes = [f"Say that this covers magnitude {minimum:g} and up. Smaller ones are not listed."]
    if not quakes:
        notes.insert(0, "The USGS lists none for what this covers.")
    elif len(quakes) >= QUAKE_LIMIT:
        notes.append(f"Only the first {QUAKE_LIMIT} are listed, so this is not a full count.")
    result["note"] = " ".join(notes)
    result["sources"] = [
        {
            "name": "US Geological Survey: recent earthquakes",
            "url": "https://earthquake.usgs.gov/earthquakes/map/",
        }
    ]
    return result


# ---------- Books ----------


def _book_key(title: str) -> str:
    title = re.sub(r"^(?:the|a|an)\s+", "", title.casefold())
    return re.sub(r"[^a-z0-9]+", " ", title.split(":", 1)[0]).strip()


async def books(
    client: httpx.AsyncClient, title: str | None, author: str | None
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "fields": "key,title,author_name,edition_count",
        "limit": 20,
    }
    if title:
        params["title"] = title
    if author:
        params["author"] = author
    if not title:
        params["sort"] = "editions"
    payload = await get_json(
        client,
        "https://openlibrary.org/search.json",
        params,
        provider="Open Library",
        timeout=12.0,
    )
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    wanted_names = set(re.findall(r"\w+", author.casefold())) if author else set()
    for item in _dicts(_dict(payload).get("docs")):
        name = _text(item.get("title"))
        authors = _strings(item.get("author_name"))
        if wanted_names:
            # The author asked for comes first, also in a collection by many. A result
            # without them only shares a word with the name.
            asked = [
                person
                for person in authors
                if wanted_names <= set(re.findall(r"\w+", person.casefold()))
            ]
            if not asked:
                continue
            authors = asked + [person for person in authors if person not in asked]
        key = (_book_key(name), authors[0].casefold() if authors else "")
        if not name or key in seen:
            continue
        seen.add(key)
        editions = item.get("edition_count")
        rows.append(
            {
                "title": name[:200],
                "authors": authors[:4],
                "editions": editions if isinstance(editions, int) else None,
            }
        )
    if title:
        # The book itself before studies and guides that have its name in theirs.
        wanted = _book_key(title)
        rows.sort(key=lambda row: (_book_key(row["title"]) != wanted, -(row["editions"] or 0)))
    if not rows:
        raise _not_found("Open Library has no book that matches")
    query = quote(" ".join(part for part in (title, author) if part))
    return {
        "books": rows[:12],
        # Its first-published years are the earliest on any edition record, typos
        # included, so they are left out instead of being passed on as facts.
        "note": "Open Library's publication years are unreliable and not included.",
        "sources": [{"name": "Open Library", "url": f"https://openlibrary.org/search?q={query}"}],
    }


# ---------- Exchange rates ----------


async def exchange_rate(client: httpx.AsyncClient, base: str, quote_code: str) -> dict[str, Any]:
    payload = await get_json(
        client,
        "https://api.frankfurter.dev/v1/latest",
        {"base": base, "symbols": quote_code},
        provider="The exchange rate service",
        missing=True,
    )
    rate = _dict(_dict(payload).get("rates")).get(quote_code)
    if not isinstance(rate, int | float) or isinstance(rate, bool) or rate <= 0:
        raise _not_found(
            f"The European Central Bank publishes no rate between {base} and {quote_code}"
        )
    return {
        "base": base,
        "quote": quote_code,
        "rate": rate,
        "published": _text(_dict(payload).get("date")) or None,
        "sources": [
            {
                "name": "European Central Bank exchange rates, through Frankfurter",
                "url": "https://frankfurter.dev/",
            }
        ],
    }
