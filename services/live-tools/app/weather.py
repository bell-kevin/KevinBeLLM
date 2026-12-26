# SPDX-License-Identifier: AGPL-3.0-or-later
"""Weather, air quality, and official alerts for one place."""

from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Any

import httpx
from fastapi import HTTPException

from .places import NWS_COUNTRY_CODES, Place, compass_point
from .upstream import get_json


FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
ALERTS_URL = "https://api.weather.gov/alerts/active"

WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}
_DRY_CODES = frozenset({0, 1, 2, 3})
_FOG_CODES = frozenset({45, 48})
_SEVERITY_ORDER = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
MAX_ALERTS = 6
# An answer with one of these words used that part of the report, and not only the forecast.
AIR_QUALITY_WORDS = ["quality", "AQI", "pollution", "smog"]
ALERT_WORDS = [
    "alert", "alerts", "warning", "warnings", "watch", "watches", "advisory", "advisories",
]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def weather_description(code: Any) -> str:
    try:
        return WEATHER_CODES.get(int(code), f"Weather code {code}")
    except (TypeError, ValueError):
        return "Unknown"


def day_condition(code: Any, chance: float | None, cloud_cover: float | None) -> str:
    """Describe a whole day without overstating its worst hour.

    A day's code is the worst one expected in any hour, so a mostly sunny day with an
    8% chance of rain can carry the code for drizzle. The chance decides instead: rain
    or snow is named from 30%, and below that the day is described by its sky.
    """
    description = weather_description(code)
    if code in _FOG_CODES:
        return f"{description} at times"
    if code not in _DRY_CODES and chance is None:
        return description
    if code not in _DRY_CODES and chance is not None:
        if chance >= 60:
            return f"{description} at times"
        if chance >= 30:
            return f"A chance of {description[0].lower()}{description[1:]}"
    if cloud_cover is None:
        return description if code in _DRY_CODES else "Mostly dry"
    for limit, sky in ((20, "Clear"), (40, "Mostly clear"), (70, "Partly cloudy"), (90, "Mostly cloudy")):
        if cloud_cover < limit:
            return sky
    return "Cloudy"


def aqi_band(aqi: float) -> str:
    """The EPA's name for a US air quality index value."""
    for limit, name in (
        (50, "good"),
        (100, "moderate"),
        (150, "unhealthy for sensitive groups"),
        (200, "unhealthy"),
        (300, "very unhealthy"),
    ):
        if aqi <= limit:
            return name
    return "hazardous"


def _wind_from(values: dict[str, Any], key: str) -> dict[str, str]:
    """Wind is named by where it comes from, in words instead of degrees."""
    degrees = _number(values.pop(key, None))
    return {} if degrees is None else {"wind_from": compass_point(degrees)}


def _daily_rows(forecast: dict[str, Any]) -> list[dict[str, Any]]:
    daily = _dict(forecast.get("daily"))
    rows: list[dict[str, Any]] = []
    for index, day in enumerate(daily.get("time") or []):
        values = {
            key: column[index]
            for key, column in daily.items()
            if key != "time" and isinstance(column, list) and index < len(column)
        }
        # The first row is today.
        row: dict[str, Any] = _day_names(day, daily["time"][0])
        row["condition"] = day_condition(
            values.pop("weather_code", None),
            _number(values.get("precipitation_probability_max")),
            _number(values.pop("cloud_cover_mean", None)),
        )
        row |= _wind_from(values, "wind_direction_10m_dominant")
        rows.append(row | values)
    return rows


async def _forecast(
    client: httpx.AsyncClient, place: Place, days: int, *, imperial: bool
) -> dict[str, Any]:
    payload = await get_json(
        client,
        FORECAST_URL,
        {
            "latitude": place.latitude,
            "longitude": place.longitude,
            "timezone": "auto",
            "forecast_days": days,
            "temperature_unit": "fahrenheit" if imperial else "celsius",
            "wind_speed_unit": "mph" if imperial else "kmh",
            "precipitation_unit": "inch" if imperial else "mm",
            "current": ",".join(
                [
                    "temperature_2m",
                    "apparent_temperature",
                    "relative_humidity_2m",
                    "is_day",
                    "precipitation",
                    "rain",
                    "showers",
                    "snowfall",
                    "weather_code",
                    "cloud_cover",
                    "wind_speed_10m",
                    "wind_direction_10m",
                    "wind_gusts_10m",
                ]
            ),
            "daily": ",".join(
                [
                    "weather_code",
                    "temperature_2m_max",
                    "temperature_2m_min",
                    # What "current" has, a coming day has too, or an answer about
                    # tomorrow borrows it from now.
                    "apparent_temperature_max",
                    "apparent_temperature_min",
                    "relative_humidity_2m_mean",
                    "sunrise",
                    "sunset",
                    "precipitation_sum",
                    "snowfall_sum",
                    "precipitation_probability_max",
                    "cloud_cover_mean",
                    "wind_speed_10m_max",
                    "wind_gusts_10m_max",
                    "wind_direction_10m_dominant",
                    "uv_index_max",
                ]
            ),
        },
        provider="The Open-Meteo forecast",
        timeout=10.0,
    )
    if not _dict(_dict(payload).get("current")):
        raise HTTPException(status_code=502, detail="The Open-Meteo forecast sent no weather")
    return payload


def _day_names(day: str, today: str) -> dict[str, str]:
    """A date with its weekday, and "today" or "tomorrow" where that is what it is."""
    names = {"date": day}
    try:
        wanted = date.fromisoformat(day)
        names["weekday"] = f"{wanted:%A}"
        ahead = (wanted - date.fromisoformat(today)).days
    except (TypeError, ValueError):
        return names
    if ahead in (0, 1):
        names["day"] = ("today", "tomorrow")[ahead]
    return names


def _air(values: dict[str, Any]) -> dict[str, Any]:
    aqi = values["us_aqi"]
    return {
        "us_aqi": round(aqi),
        "meaning": aqi_band(aqi),
        "pm2_5_micrograms_per_m3": _number(values.get("pm2_5")),
        "ozone_micrograms_per_m3": _number(values.get("ozone")),
    }


async def _air_quality(client: httpx.AsyncClient, place: Place, days: int) -> dict[str, Any]:
    payload = _dict(
        await get_json(
            client,
            AIR_QUALITY_URL,
            {
                "latitude": place.latitude,
                "longitude": place.longitude,
                "timezone": "auto",
                "forecast_days": days,
                "current": "us_aqi,pm2_5,ozone",
                "hourly": "us_aqi,pm2_5,ozone",
            },
            provider="The Open-Meteo air quality forecast",
            attempts=1,
        )
    )
    current, hourly = _dict(payload.get("current")), _dict(payload.get("hourly"))
    now = _number(current.get("us_aqi"))
    # This service has hours and no days, so a day's figure is its worst hour. For
    # today only the hours that are still to come count.
    started = current.get("time") if isinstance(current.get("time"), str) else ""
    worst: dict[str, dict[str, float]] = {}
    for measure in ("us_aqi", "pm2_5", "ozone"):
        for hour, value in zip(hourly.get("time") or [], hourly.get(measure) or [], strict=False):
            amount = _number(value)
            if (
                not isinstance(hour, str)
                or amount is None
                or (hour[:10] == started[:10] and hour < started)
            ):
                continue
            day = worst.setdefault(hour[:10], {})
            day[measure] = max(amount, day.get(measure, 0))
    worst = {day: highest for day, highest in worst.items() if "us_aqi" in highest}
    if now is None and not worst:
        raise HTTPException(status_code=502, detail="The air quality forecast sent no data")
    result: dict[str, Any] = {"status": "available"}
    if now is not None:
        result["now"] = _air(current)
    result["by_day"] = [
        _day_names(day, started[:10]) | _air(highest) for day, highest in sorted(worst.items())
    ]
    result["note"] = (
        "Each day has its highest hour, and today's are the hours still to come. Modelled over "
        "a wide area, so smoke or smog in one valley can differ."
    )
    return result


def _alert_summary(alert: dict[str, Any]) -> str:
    """The "* WHAT..." part of an alert, which says what to expect."""
    description = alert.get("description")
    match = re.search(
        r"\*\s*WHAT\.\.\.(.*?)(?:\n\s*\n|\n\s*\*|$)",
        description if isinstance(description, str) else "",
        re.DOTALL,
    )
    text = " ".join((match.group(1) if match else str(alert.get("headline") or "")).split())
    return text if len(text) <= 400 else text[:400].rsplit(" ", 1)[0] + " …"


async def _alerts(client: httpx.AsyncClient, place: Place) -> dict[str, Any]:
    payload = await get_json(
        client,
        ALERTS_URL,
        {"point": f"{place.latitude:.4f},{place.longitude:.4f}"},
        provider="The National Weather Service",
        attempts=1,
    )
    features = _dict(payload).get("features")
    if not isinstance(features, list):
        raise HTTPException(status_code=502, detail="The National Weather Service sent no list")
    active: dict[tuple[Any, Any], dict[str, Any]] = {}
    for feature in features:
        alert = _dict(_dict(feature).get("properties"))
        if (
            not isinstance(alert.get("event"), str)
            or alert.get("status") != "Actual"
            or alert.get("messageType") == "Cancel"
        ):
            continue
        until = alert.get("ends") or alert.get("expires")
        active.setdefault((alert["event"], until), alert | {"until": until})
    ordered = sorted(
        active.values(), key=lambda alert: _SEVERITY_ORDER.get(str(alert.get("severity")), 4)
    )
    result: dict[str, Any] = {
        "status": "available",
        "active": [
            {
                "event": alert["event"],
                "severity": alert.get("severity"),
                "from": alert.get("onset") or alert.get("effective"),
                "until": alert["until"],
                "what": _alert_summary(alert),
            }
            for alert in ordered[:MAX_ALERTS]
        ],
    }
    if not ordered:
        result["note"] = (
            "The National Weather Service has no alerts in effect here now. It can still issue "
            "one for a coming day."
        )
    elif len(ordered) > MAX_ALERTS:
        result["note"] = f"{len(ordered) - MAX_ALERTS} more alerts are not listed."
    return result


def _or_unavailable(result: Any) -> dict[str, Any]:
    """The forecast is still useful without these, but their absence must be plain."""
    if isinstance(result, HTTPException):
        return {
            "status": "unavailable",
            "note": f"{result.detail}. Say that this part could not be checked.",
        }
    if isinstance(result, BaseException):
        raise result
    return result


async def report(
    client: httpx.AsyncClient, place: Place, days: int, *, imperial: bool
) -> dict[str, Any]:
    async def alerts() -> dict[str, Any]:
        if place.country_code not in NWS_COUNTRY_CODES:
            return {
                "status": "not covered",
                "note": "Official alerts are only available here for places in the United States.",
            }
        return await _alerts(client, place)

    forecast, air, active_alerts = await asyncio.gather(
        _forecast(client, place, days, imperial=imperial),
        _air_quality(client, place, days),
        alerts(),
        return_exceptions=True,
    )
    if isinstance(forecast, BaseException):
        raise forecast
    air = _or_unavailable(air)
    active_alerts = _or_unavailable(active_alerts)
    current = dict(_dict(forecast.get("current")))
    current.pop("interval", None)
    current["condition"] = weather_description(current.pop("weather_code", None))
    current |= _wind_from(current, "wind_direction_10m")
    sources = [
        {
            "name": f"Weather for {place.name}: data by Open-Meteo.com (CC BY 4.0)",
            "url": "https://open-meteo.com/",
        }
    ]
    if air["status"] == "available":
        sources.append(
            {
                "name": "Air quality: CAMS through Open-Meteo",
                "url": "https://open-meteo.com/en/docs/air-quality-api",
                "about": AIR_QUALITY_WORDS,
            }
        )
    if active_alerts["status"] == "available":
        sources.append(
            {
                "name": "Weather alerts: US National Weather Service",
                "url": "https://www.weather.gov/",
                "about": ALERT_WORDS,
            }
        )
    units = _dict(forecast.get("daily_units")) | _dict(forecast.get("current_units"))
    return {
        "units": {
            key: "mph" if unit == "mp/h" else unit
            for key, unit in units.items()
            # "iso8601", "wmo code" and "" say nothing to a reader.
            if isinstance(unit, str)
            and unit not in {"", "iso8601", "seconds", "wmo code"}
            and key != "cloud_cover_mean"
            and not key.startswith("wind_direction")
        },
        "current": current,
        "daily_forecast": _daily_rows(forecast),
        "air_quality": air,
        "alerts": active_alerts,
        "sources": sources,
        "attribution": "Weather data by Open-Meteo.com (CC BY 4.0)",
    }
