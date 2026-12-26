# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clock, calendar, and US holiday arithmetic, worked out on this server."""

from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, tzinfo
from functools import partial
from zoneinfo import ZoneInfo

from .tool_error import ToolError


MAX_ADDED_DAYS = 366_000

MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "january jan", "february feb", "march mar", "april apr", "may", "june jun",
            "july jul", "august aug", "september sept sep", "october oct",
            "november nov", "december dec",
        ),
        1,
    )
    for name in names.split()
}  # fmt: skip


def _fixed(month: int, day: int) -> Callable[[int], date]:
    return lambda year: date(year, month, day)


def _nth(month: int, weekday: int, number: int) -> Callable[[int], date]:
    """The nth weekday (Monday is 0) of a month, or the last one for -1."""

    def on(year: int) -> date:
        if number < 0:
            last = date(year, month, monthrange(year, month)[1])
            return last - timedelta(days=(last.weekday() - weekday) % 7)
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (number - 1))

    return on


def easter(year: int) -> date:
    """Easter Sunday in Western churches, by the anonymous Gregorian method."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * offset) // 451
    month, day = divmod(h + offset - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _easter_offset(days: int) -> Callable[[int], date]:
    return lambda year: easter(year) + timedelta(days=days)


# name, pattern without apostrophes, date in a year, first year it was observed
_HOLIDAYS: tuple[tuple[str, str, Callable[[int], date]], ...] = (
    ("New Year's Eve", r"new years? eve", _fixed(12, 31)),
    ("New Year's Day", r"new years?(?: day)?", _fixed(1, 1)),
    ("Martin Luther King Jr. Day", r"(?:martin luther king|mlk)(?: jr\.?)?(?: day)?", _nth(1, 0, 3)),
    ("Groundhog Day", r"groundhogs? day", _fixed(2, 2)),
    ("Valentine's Day", r"valentines?(?: day)?", _fixed(2, 14)),
    ("Presidents' Day", r"presidents? day|washingtons birthday", _nth(2, 0, 3)),
    ("Ash Wednesday", r"ash wednesday", _easter_offset(-46)),
    ("St. Patrick's Day", r"(?:st\.?|saint) patricks?(?: day)?", _fixed(3, 17)),
    ("Palm Sunday", r"palm sunday", _easter_offset(-7)),
    ("Good Friday", r"good friday", _easter_offset(-2)),
    ("Easter", r"easter(?: sunday)?", easter),
    ("Mother's Day", r"mothers? day", _nth(5, 6, 2)),
    ("Memorial Day", r"memorial day", _nth(5, 0, -1)),
    ("Father's Day", r"fathers? day", _nth(6, 6, 3)),
    ("Juneteenth", r"juneteenth", _fixed(6, 19)),
    ("Independence Day", r"independence day|(?:fourth|4th) of july", _fixed(7, 4)),
    ("Pioneer Day", r"pioneer day", _fixed(7, 24)),
    ("Labor Day", r"labou?r day", _nth(9, 0, 1)),
    ("Columbus Day and Indigenous Peoples' Day", r"columbus day|indigenous peoples? day", _nth(10, 0, 2)),
    ("Halloween", r"halloween", _fixed(10, 31)),
    ("Election Day", r"election day", lambda year: _nth(11, 0, 1)(year) + timedelta(days=1)),
    ("Veterans Day", r"veterans? day", _fixed(11, 11)),
    ("Thanksgiving", r"thanksgiving(?: day)?", _nth(11, 3, 4)),
    ("Black Friday", r"black friday", lambda year: _nth(11, 3, 4)(year) + timedelta(days=1)),
    ("Christmas Eve", r"(?:christmas|xmas) eve", _fixed(12, 24)),
    ("Christmas", r"(?:christmas|xmas)(?: day)?", _fixed(12, 25)),
)  # fmt: skip


def known_zone(name: str | None) -> ZoneInfo | None:
    """A time zone by its IANA name, or None when this system does not have it."""
    if not name or not re.fullmatch(r"[A-Za-z0-9_+\-/]{1,64}", name):
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


def spoken_date(day: date) -> str:
    return f"{day:%A}, {day:%B} {day.day}, {day.year}"


def spoken_time(moment: datetime) -> str:
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment:%M} {'AM' if moment.hour < 12 else 'PM'}"


def clock(zone: tzinfo, now: datetime | None = None) -> dict[str, str]:
    moment = (now or datetime.now(UTC)).astimezone(zone)
    offset = moment.strftime("%z")
    return {
        "date": spoken_date(moment.date()),
        "time": spoken_time(moment),
        "time_24_hour": f"{moment:%H:%M}",
        "utc_offset": f"{offset[:3]}:{offset[3:5]}",
    }


def _in_year(
    on: Callable[[int], date], year: int | None, today: date, nearest: bool = False
) -> date:
    """This year's date, or next year's when this year's has gone by."""
    if year is not None:
        return on(year)
    if nearest:
        return min(
            (on(today.year + step) for step in (-1, 0, 1)), key=lambda day: abs(day - today)
        )
    day = on(today.year)
    return day if day >= today else on(today.year + 1)


def _checked_date(year: int, month: int, day: int, text: str) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ToolError(f"{text} is not a date that exists") from exc


def read_date(text: str, today: date, *, nearest: bool = False) -> tuple[date, str | None]:
    """Read a date or a holiday name. Without a year, the next one is meant, or the nearest."""
    plain = re.sub(r"\s+", " ", text.casefold().replace("’", "").replace("'", "")).strip(" .?")
    if plain in {"today", "now"}:
        return today, None
    if plain in {"tomorrow", "yesterday"}:
        return today + timedelta(days=1 if plain == "tomorrow" else -1), None
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", plain):
        return _checked_date(*(int(part) for part in match.groups()), text), None
    year_match = re.search(r"(?:^|[\s,])(\d{4})$", plain)
    year = int(year_match.group(1)) if year_match else None
    named = plain[: year_match.start()].strip(" ,") if year_match else plain
    if year is not None and not 1 <= year <= 9998:
        raise ToolError("Years from 1 to 9998 can be worked out")
    for name, pattern, on in _HOLIDAYS:
        if re.fullmatch(rf"(?:the )?(?:{pattern})", named):
            if year is not None and year < 1583:
                raise ToolError("Holidays are worked out for the years from 1583 on")
            return _in_year(on, year, today, nearest), name
    match = re.fullmatch(r"([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?", named)
    if match and match.group(1) in MONTHS:
        month, day = MONTHS[match.group(1)], int(match.group(2))
    else:
        match = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: of)? ([a-z]+)\.?", named)
        if not match or match.group(2) not in MONTHS:
            raise ToolError(
                f"{text.strip()[:40]} is not a date known here. Write it as 2027-07-04, "
                "or name a US holiday, like Thanksgiving 2027"
            )
        month, day = MONTHS[match.group(2)], int(match.group(1))
    if nearest and year is None and (month, day) != (2, 29):
        on = partial(_checked_date, month=month, day=day, text=text)
        return _in_year(on, None, today, nearest), None
    # February 29 without a year is the next leap day.
    for candidate in [year] if year is not None else range(today.year, today.year + 9):
        try:
            found = date(candidate, month, day)
        except ValueError:
            continue
        if year is not None or found >= today:
            return found, None
    raise ToolError(f"{text.strip()[:40]} is not a date that exists")


def _calendar_span(first: date, second: date) -> str:
    """The difference in years, months and days, the way an age is counted."""
    months = (second.year - first.year) * 12 + second.month - first.month
    if second.day < first.day:
        months -= 1
    year, month = divmod(first.year * 12 + first.month - 1 + months, 12)
    last_day = monthrange(year, month + 1)[1]
    days = (second - date(year, month + 1, min(first.day, last_day))).days
    parts = [
        f"{amount} {name}{'' if amount == 1 else 's'}"
        for amount, name in ((months // 12, "year"), (months % 12, "month"), (days, "day"))
        if amount
    ]
    return ", ".join(parts) or "0 days"


def compare(
    today: date, wanted: str | None, start: str | None, add_days: int | None
) -> dict[str, object]:
    """Name a date's weekday and its distance from another date, today by default."""
    first = read_date(start, today)[0] if start else today
    if add_days is not None:
        if not -MAX_ADDED_DAYS <= add_days <= MAX_ADDED_DAYS:
            raise ToolError("add_days is too large")
        try:
            day, holiday = first + timedelta(days=add_days), None
        except OverflowError as exc:
            raise ToolError("That date is outside the calendar") from exc
    elif wanted:
        day, holiday = read_date(wanted, today)
    else:
        # A start alone asks how long ago it was, or how far off it is.
        day, holiday = today, None
    result: dict[str, object] = {"date": spoken_date(day), "iso_date": day.isoformat()}
    if holiday:
        result["holiday"] = holiday
    if first != today:
        result["counted_from"] = spoken_date(first)
    difference = (day - first).days
    if day != first:
        result["days_between"] = abs(difference)
        result["direction"] = "after" if difference > 0 else "before"
        result["as_years_months_days"] = _calendar_span(min(first, day), max(first, day))
    elif first == today:
        result["note"] = "That is today."
    if day.year < 1583 or first.year < 1583:
        result["calendar_note"] = "Counted in the Gregorian calendar, which began in 1582."
    return result
