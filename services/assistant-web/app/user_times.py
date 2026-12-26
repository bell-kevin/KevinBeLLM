# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clock times of a page or a search result, put into the user's own time zone.

"7:30 p.m. ET" becomes "5:30 PM MT (7:30 p.m. ET)" before a model reads it. Models get such
sums wrong now and then, above all around midnight. A time without a zone stays as it is,
unless the page says what zone its times are in: "All times Eastern", or a column with the
heading "Time (EST)".
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo

from .dates import MONTHS, known_zone, spoken_time
from .tool_error import ToolError


# What pages call a zone. "EST" is written for Eastern time in July as well, so the letters
# in the middle say nothing. India, Ireland and Israel all write IST, so that one is left out.
_ZONES = {
    r"E[SD]?T|Eastern(?: (?:Standard|Daylight))?(?: Time)?": "America/New_York",
    r"C[SD]?T|Central(?: (?:Standard|Daylight))?(?: Time)?": "America/Chicago",
    r"M[SD]?T|Mountain(?: (?:Standard|Daylight))?(?: Time)?": "America/Denver",
    r"P[SD]?T|Pacific(?: (?:Standard|Daylight))?(?: Time)?": "America/Los_Angeles",
    r"AK[SD]?T|Alaska(?: Time)?": "America/Anchorage",
    r"HA?ST|Hawaii(?: Time)?": "Pacific/Honolulu",
    r"UTC|GMT|Z(?!\w)": "UTC",
    r"BST": "Europe/London",
    r"CES?T|Central European(?: Summer)?(?: Time)?": "Europe/Berlin",
    r"JST": "Asia/Tokyo",
    r"KST": "Asia/Seoul",
    r"AE[SD]T": "Australia/Sydney",
}
_LABELS = {"ES": "ET", "CS": "CT", "MS": "MT", "PS": "PT", "AKS": "AKT"}
_LONG_LABELS = {
    "ET": "Eastern time (ET)",
    "CT": "Central time (CT)",
    "MT": "Mountain time (MT)",
    "PT": "Pacific time (PT)",
    "AKT": "Alaska time (AKT)",
}
# Clocks of these read 19:30. "7:30 ET" may be the morning or the evening.
_WITH_24_HOURS = ("UTC", "Europe/", "Asia/", "Australia/")

# European zones come first, or "Central European" would be read as Central time.
_ZONE = "|".join(sorted(_ZONES, key=lambda names: "European" not in names))
_CLOCK = (
    r"(?:(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s?(?:[ap]\.\s?m\.|[ap]m\b)"
    r"|(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])|\bnoon\b)"
)
_TO = r"\s?(?:-|\u2013|\u2014|\bto\b)\s?"
_BETWEEN = rf"(?:{_TO}|\s?(?:,? and\b|\bor\b|,|&)\s?)"
# The first of "7-10 p.m." has its half of the day at the second.
_FROM = rf"(?:(?:1[0-2]|[1-9])(?::[0-5]\d)?{_TO})?"
_TIMES = re.compile(
    rf"(?<![\w:.,/$-])(?P<times>(?:{_CLOCK}{_BETWEEN}){{0,5}}{_FROM}{_CLOCK})"
    rf"(?P<gap>\s?\(?)"
    rf"(?:(?P<zone>(?-i:{_ZONE})|(?<=m\s)(?:et|ct|mt|pt))\b\)?)?",
    re.IGNORECASE,
)
_ONE_TIME = re.compile(
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d\d))?\s?(?P<half>[ap])?(?:\.?\s?m\b\.?)?|(?P<noon>noon)",
    re.IGNORECASE,
)
_WHOLE_PAGE = re.compile(
    rf"\b[Tt]imes (?:(?:are|is|listed|shown|given|in|all|below|and dates) )*\(?(?P<zone>{_ZONE})\b"
)
_COLUMN = re.compile(
    r"\b(?:[Tt]imes?|TIMES?|[Kk]ick-?off|[Tt]ip-?off|[Ss]tart)\s?[(/,]?\s?"
    rf"(?P<zone>{_ZONE})\b"
)
# A row can hold line breaks, so a table ends only after some lines without a cell.
_LINES_AFTER_ROW = 15
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE = re.compile(
    rf"(?i)\b(?:(?P<month>{_MONTH})\.? (?P<day>\d{{1,2}})"
    rf"|(?P<day2>\d{{1,2}})(?:st|nd|rd|th)? (?P<month2>{_MONTH})\.?)"
    r"(?!\d)(?:st|nd|rd|th)?(?:,? (?P<year>\d{4}))?|\b(?P<iso>\d{4}-\d\d-\d\d)\b"
)


def named_zone(name: str) -> tzinfo | None:
    """The zone that a page or a model calls "ET", "Eastern time" or "America/New_York"."""
    plain = " ".join(name.split()).strip("().")
    for names, key in _ZONES.items():
        if re.fullmatch(rf"(?:{names})(?: time)?", plain, re.IGNORECASE):
            return UTC if key == "UTC" else ZoneInfo(key)
    return known_zone(plain)


def zone_label(zone: tzinfo, at: datetime | None = None) -> str:
    """ "MT" for Denver all year, "CET" for Berlin in winter."""
    year = (at or datetime.now(UTC)).year
    winter, summer = (datetime(year, month, 15, 12, tzinfo=zone).tzname() or "" for month in (1, 7))
    if winter != summer and winter[:-1] in _LABELS:
        return _LABELS[winter[:-1]]
    name = (at.astimezone(zone).tzname() if at else winter) or ""
    return name if name.isalpha() else f"in the time of {_city(zone)}"


def zone_name(zone: tzinfo) -> str:
    label = zone_label(zone)
    return _LONG_LABELS.get(label, f"the time of {_city(zone)}")


def _city(zone: tzinfo) -> str:
    return str(zone).rsplit("/", 1)[-1].replace("_", " ")


def spoken_moment(moment: datetime, zone: tzinfo) -> str:
    """ "Fri, Dec 25, 3:00 PM MT" """
    there = moment.astimezone(zone)
    return f"{there:%a}, {there:%b} {there.day}, {spoken_time(there)} {zone_label(zone, moment)}"


@lru_cache(maxsize=256)
def _difference(source: tzinfo, zone: tzinfo, day: date | None, year: int) -> timedelta | None:
    """How far the user's clock is ahead, or None when that depends on a day nobody named."""

    def on(when: date) -> timedelta:
        noon = datetime(when.year, when.month, when.day, 12, tzinfo=source)
        ahead = noon.astimezone(zone).utcoffset() or timedelta()
        return ahead - (noon.utcoffset() or timedelta())

    if day:
        return on(day)
    # Summer time starts and ends in different weeks in America and in Europe.
    all_year = {on(date(year, month, when)) for month in range(1, 13) for when in (1, 20)}
    return all_year.pop() if len(all_year) == 1 else None


def _read_clock(text: str, half: str | None = None) -> tuple[int, str | None] | None:
    """Minutes after midnight, and "a" or "p" when the time says so."""
    match = _ONE_TIME.search(text)
    if not match:
        return None
    if match["noon"]:
        return 12 * 60, "p"
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    said = (match["half"] or "").casefold() or half
    if said:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if said == "p" else 0)
    return (hour * 60 + minute, said) if hour < 24 else None


def _spoken(minutes: int) -> tuple[str, int]:
    """A time after a sum, and the days that it went over midnight."""
    days, minutes = divmod(minutes, 24 * 60)
    return spoken_time(datetime(2000, 1, 1) + timedelta(minutes=minutes)), days


def _day_words(days: int) -> str:
    return {-1: " the day before", 1: " the next day"}.get(days, "")


def _named_day(line: str, today: date) -> date | None:
    """The day that a line names, if it names one. Without a year, the nearest is meant."""
    days = set()
    for match in _DATE.finditer(line):
        try:
            if match["iso"]:
                days.add(date.fromisoformat(match["iso"]))
                continue
            month = MONTHS[(match["month"] or match["month2"]).casefold()]
            day = int(match["day"] or match["day2"])
            if match["year"]:
                days.add(date(int(match["year"]), month, day))
            else:
                near = (date(today.year + step, month, day) for step in (-1, 0, 1))
                days.add(min(near, key=lambda other: abs((other - today).days)))
        except ValueError:
            continue
    return days.pop() if len(days) == 1 else None


def _converted(
    match: re.Match[str], default: tzinfo | None, zone: tzinfo, day: date | None, today: date
) -> str:
    source = named_zone(match["zone"]) if match["zone"] else default
    if source is None or str(source) == str(zone):
        return match[0]
    parts = re.split(rf"({_BETWEEN})", match["times"], flags=re.IGNORECASE)
    ahead = _difference(source, zone, day, today.year)
    if ahead is None:
        return match[0]
    label = zone_label(zone)
    last = len(parts) - 1
    later: tuple[int, str | None] = (0, None)
    # From the last to the first, since "7-10 p.m." says which half of the day at its end.
    for at in range(last, -1, -2):
        clock = _read_clock(parts[at], later[1])
        if clock is None:
            return match[0]
        minutes, half = clock
        in_24_hours = str(source).startswith(_WITH_24_HOURS) or minutes >= 13 * 60
        # A time with no zone of its own is only read as one when it says "p.m.".
        if half is None and not (match["zone"] and in_24_hours):
            return match[0]
        if at < last and minutes > later[0] and not re.search(r"(?i)[ap]\.?\s?m|noon", parts[at]):
            # "11-2 p.m." starts in the morning.
            minutes -= 12 * 60
        later = (minutes, half)
        spoken, days = _spoken(minutes + int(ahead.total_seconds() // 60))
        parts[at] = f"{spoken}{f' {label}' if at == last else ''}{_day_words(days)}"
    if match["zone"]:
        said, after = " ".join(match[0].split()), match[0][len(match[0].rstrip()) :]
    else:
        said, after = f"{match['times']} {zone_label(source)}", match["gap"]
    return f"{''.join(parts)} ({said}){after}"


def in_user_time(text: str, zone: tzinfo | None, today: date) -> str:
    """The text with the user's own time ahead of each time whose zone is known."""
    if zone is None:
        return text
    stated = {match["zone"] for match in _WHOLE_PAGE.finditer(text)}
    zones = {str(named_zone(name)) for name in stated}
    whole_page = named_zone(stated.pop()) if len(zones) == 1 else None
    return "\n".join(_lines(text, zone, today, whole_page))


def _lines(
    text: str, zone: tzinfo, today: date, whole_page: tzinfo | None
) -> Iterator[str]:
    column: tzinfo | None = None
    since_row = 0
    for line in text.split("\n"):
        row = " | " in line
        since_row = 0 if row else since_row + 1
        heading = _COLUMN.search(line) if row else None
        if heading:
            column = named_zone(heading["zone"])
        elif since_row > _LINES_AFTER_ROW:
            column = None
        default = column or whole_page
        day = _named_day(line, today)
        yield _TIMES.sub(
            lambda match, default=default, day=day: _converted(match, default, zone, day, today),
            line,
        )


def convert_clock(
    text: str, zones: Sequence[tzinfo], day: date | None, today: date
) -> list[str]:
    """A clock time of each zone in every other one, as "7:30 PM ET is 5:30 PM MT".

    Both ways round, because a model that knows the two zones still mixes up which of them
    the time is in. The sentences say it.
    """
    clock = _read_clock(text.strip())
    if clock is None:
        raise ToolError(f"{text.strip()[:40]} is not a clock time. Write it like 7:30 PM")
    minutes, half = clock
    if half is None and ":" not in text:
        raise ToolError("Say whether that is AM or PM, like 7 PM")
    on = day or today
    said = []
    for source in zones:
        moment = datetime(on.year, on.month, on.day, tzinfo=source) + timedelta(minutes=minutes)
        said += [
            f"{spoken_moment(moment, source)} is {spoken_moment(moment, target)}"
            for target in zones
            if str(target) != str(source)
        ]
    return said
