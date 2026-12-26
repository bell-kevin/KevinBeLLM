# SPDX-License-Identifier: AGPL-3.0-or-later
"""Turn a place name into the town that was meant, not merely the first match."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from .upstream import get_json


GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}  # fmt: skip
# Longest first, so "West Virginia" is found before "Virginia".
_STATE_NAMES = sorted(US_STATES.values(), key=len, reverse=True)
_REGION_ALIASES = {
    "usa": "us",
    "u.s.": "us",
    "u.s.a.": "us",
    "america": "us",
    "united states of america": "united states",
    "uk": "gb",
    "u.k.": "gb",
    "great britain": "gb",
    "washington dc": "district of columbia",
    "d.c.": "district of columbia",
}
# The countries and territories that the US National Weather Service covers.
NWS_COUNTRY_CODES = frozenset({"us", "pr", "gu", "vi", "as", "mp"})


COMPASS_POINTS = (
    "north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest",
)  # fmt: skip


def compass_point(degrees: float) -> str:
    """The nearest of the eight points. North is 0 and east is 90."""
    return COMPASS_POINTS[round(degrees / 45) % 8]


@dataclass(frozen=True, slots=True)
class Place:
    name: str
    latitude: float
    longitude: float
    time_zone: str | None
    country_code: str
    # Same-named places that were passed over, so an answer can mention them.
    others: tuple[str, ...] = field(default=())


def split_place(text: str) -> tuple[str, list[str]]:
    """Split "Salt Lake City UT" or "Paris, France" into a name and its regions."""
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        return "", []
    name, regions = parts[0], parts[1:]
    if not regions and name.casefold() not in {state.casefold() for state in _STATE_NAMES}:
        words = name.split()
        state = next(
            (
                state
                for state in _STATE_NAMES
                if re.search(rf"\s{state.replace(' ', chr(92) + 's+')}$", name, re.IGNORECASE)
            ),
            None,
        )
        if state:
            name = " ".join(words[: -len(state.split())])
            regions = [state]
        elif len(words) > 1 and len(words[-1]) == 2 and words[-1].upper() in US_STATES:
            name = " ".join(words[:-1])
            regions = [words[-1]]
    spelled = [
        US_STATES.get(region.upper(), region) if len(region) == 2 else region
        for region in regions
    ]
    return name, spelled


def _fields(result: dict[str, Any]) -> list[str]:
    values = [
        result.get(key) for key in ("admin1", "admin2", "admin3", "country", "country_code")
    ]
    return [value.casefold() for value in values if isinstance(value, str) and value]


def _in_regions(result: dict[str, Any], regions: list[str]) -> bool:
    """Every region given must match, so "London, Ontario, Canada" stays in Canada."""
    fields = _fields(result)
    for region in regions:
        wanted = region.casefold()
        wanted = _REGION_ALIASES.get(wanted, wanted)
        # A two-letter code has to match whole: "de" is Germany, not Delaware.
        if not any(
            value == wanted or (len(wanted) > 2 and value.startswith(wanted)) for value in fields
        ):
            return False
    return True


def _same_clock(first: Any, second: str, now: datetime) -> bool:
    try:
        return (
            now.astimezone(ZoneInfo(first)).utcoffset()
            == now.astimezone(ZoneInfo(second)).utcoffset()
        )
    except (TypeError, KeyError, ValueError, OSError):
        return False


def _population(result: dict[str, Any]) -> int:
    value = result.get("population")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def choose_place(
    results: list[dict[str, Any]], regions: list[str], near_time_zone: str | None
) -> dict[str, Any] | None:
    """Pick the result that was most likely meant.

    With a state or country given, a namesake elsewhere is never used. Without one,
    the device's time zone breaks the tie: "Aurora" on Central Time is in Illinois,
    though the geocoder lists Colorado's first. A time zone covers a lot of
    ground, so the nearer town must be at least a fifth of the first one's size, which
    keeps "Paris" in France for someone in Texas.
    """
    if regions:
        return next((result for result in results if _in_regions(result, regions)), None)
    if not results:
        return None
    top = results[0]
    now = datetime.now(UTC)
    if not near_time_zone or _same_clock(top.get("timezone"), near_time_zone, now):
        return top
    title = str(top.get("name", "")).casefold()
    local = [
        result
        for result in results[1:]
        if str(result.get("name", "")).casefold() == title
        and _same_clock(result.get("timezone"), near_time_zone, now)
    ]
    if not local:
        return top
    nearest = max(local, key=_population)
    return nearest if _population(nearest) * 5 >= _population(top) else top


def _label(result: dict[str, Any]) -> str:
    parts = [result.get("name"), result.get("admin1")]
    if str(result.get("country_code", "")).casefold() != "us":
        parts.append(result.get("country"))
    labels: list[str] = []
    for part in parts:
        if isinstance(part, str) and part and part not in labels:
            labels.append(part)
    return ", ".join(labels)


async def find_place(
    client: httpx.AsyncClient, text: str, near_time_zone: str | None = None
) -> Place:
    name, regions = split_place(text)
    if len(name) < 2:
        raise HTTPException(status_code=404, detail="Name a town, like Boulder, Colorado")
    payload = await get_json(
        client,
        GEOCODING_URL,
        {"name": name, "count": 20, "language": "en", "format": "json"},
        provider="Open-Meteo's place search",
        timeout=6.0,
    )
    raw = payload.get("results") if isinstance(payload, dict) else None
    results = [
        item
        for item in (raw if isinstance(raw, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("latitude"), int | float)
        and isinstance(item.get("longitude"), int | float)
    ]
    chosen = choose_place(results, regions, near_time_zone)
    if chosen is None:
        elsewhere = list(dict.fromkeys(_label(result) for result in results))[:4]
        detail = f"The place search found no {name}"
        if regions:
            detail += f" in {', '.join(regions)}"
        if elsewhere and regions:
            detail += f". It does know {'; '.join(elsewhere)}"
        detail += ". Try the town's full name with its state or country"
        raise HTTPException(status_code=404, detail=detail)
    label = _label(chosen)
    title = str(chosen.get("name", "")).casefold()
    others = [
        other
        for other in dict.fromkeys(
            _label(result)
            for result in results
            if str(result.get("name", "")).casefold() == title
        )
        if other != label
    ]
    zone = chosen.get("timezone")
    return Place(
        name=label,
        latitude=float(chosen["latitude"]),
        longitude=float(chosen["longitude"]),
        time_zone=zone if isinstance(zone, str) and zone else None,
        country_code=str(chosen.get("country_code", "")).casefold(),
        others=() if regions else tuple(others[:3]),
    )
