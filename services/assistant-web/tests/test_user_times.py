# SPDX-License-Identifier: AGPL-3.0-or-later
"""Times of a page or a search result, put into the user's own zone."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import pytest

from app.tool_error import ToolError
from app.user_times import convert_clock, in_user_time, named_zone, zone_label, zone_name


DENVER = ZoneInfo("America/Denver")
TODAY = date(2026, 12, 26)


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("12 p.m. ET, ABC", "10:00 AM MT (12 p.m. ET), ABC"),
        ("at 7:30 p.m. EST.", "at 5:30 PM MT (7:30 p.m. EST)."),
        ("3:30 PM Eastern on ESPN", "1:30 PM MT (3:30 PM Eastern) on ESPN"),
        ("8 p.m. ET/5 p.m. PT", "6:00 PM MT (8 p.m. ET)/5 p.m. PT"),
        ("Noon ET", "10:00 AM MT (Noon ET)"),
        ("7:30 pm et", "5:30 PM MT (7:30 pm et)"),
        ("8 p.m. (ET)", "6:00 PM MT (8 p.m. (ET))"),
        ("20:15 ET", "6:15 PM MT (20:15 ET)"),
        # The day changes with the zone.
        ("12:30 a.m. ET", "10:30 PM MT the day before (12:30 a.m. ET)"),
        ("11:30 p.m. PT", "12:30 AM MT the next day (11:30 p.m. PT)"),
        # Several times and one zone.
        ("7-10 p.m. ET", "5:00 PM-8:00 PM MT (7-10 p.m. ET)"),
        ("11-2 p.m. ET", "9:00 AM-12:00 PM MT (11-2 p.m. ET)"),
        ("12 p.m. and 3:30 p.m. ET", "10:00 AM and 1:30 PM MT (12 p.m. and 3:30 p.m. ET)"),
        (
            "11 p.m. to 1 a.m. PT",
            "12:00 AM the next day to 2:00 AM MT (11 p.m. to 1 a.m. PT)",
        ),
        # How far UTC is from Denver depends on the day.
        ("Dec. 28, 18:00 UTC", "Dec. 28, 11:00 AM MT (18:00 UTC)"),
        ("July 4, 2027 at 18:00 GMT", "July 4, 2027 at 12:00 PM MT (18:00 GMT)"),
        ("26 December 2026, 19:30 GMT", "26 December 2026, 12:30 PM MT (19:30 GMT)"),
    ],
)
def test_a_time_with_its_zone(text: str, shown: str) -> None:
    assert in_user_time(text, DENVER, TODAY) == shown


@pytest.mark.parametrize(
    "text",
    [
        "at 3:30 p.m.",
        "11 a.m. local time",
        "5 PM MT",
        # Morning or evening, or a day that nobody named.
        "7:30 ET",
        "at 7 ET",
        "Starts 18:00 UTC",
        "Won 24-10, with 12:30 left",
        "The Eastern Conference",
        "3:45 IST",
    ],
)
def test_a_time_that_stays(text: str) -> None:
    assert in_user_time(text, DENVER, TODAY) == text


def test_numbers_beside_a_time_stay() -> None:
    text = "Utah (12-1) on channel 4, 5 and 7 p.m. ET, Week 17"
    shown = "Utah (12-1) on channel 4, 5 and 5:00 PM MT (7 p.m. ET), Week 17"
    assert in_user_time(text, DENVER, TODAY) == shown


def test_a_column_says_the_zone_of_its_rows() -> None:
    rows = ["Date | Time (EST) | Game", "Dec 26 | 12:00 p.m. | One", "Dec 27 | 12:30 a.m. | Two"]
    after = ["A line"] * 16 + ["Doors open at 3 p.m."]
    shown = in_user_time("\n".join(rows + after), DENVER, TODAY).split("\n")
    assert shown[1] == "Dec 26 | 10:00 AM MT (12:00 p.m. ET) | One"
    assert shown[2] == "Dec 27 | 10:30 PM MT the day before (12:30 a.m. ET) | Two"
    assert shown[3:] == after


@pytest.mark.parametrize(
    ("statement", "shown"),
    [
        ("All times Eastern", "5:30 PM MT (7:30 p.m. ET)"),
        ("(All times are ET.)", "5:30 PM MT (7:30 p.m. ET)"),
        ("All times are local", "7:30 p.m."),
        ("Times in ET. All times CT", "7:30 p.m."),
    ],
)
def test_a_page_says_the_zone_of_its_times(statement: str, shown: str) -> None:
    text = f"{statement}\nGame at 7:30 p.m."
    assert in_user_time(text, DENVER, TODAY) == f"{statement}\nGame at {shown}"


def test_other_devices() -> None:
    text = "8 p.m. ET"
    assert in_user_time(text, None, TODAY) == text
    assert in_user_time(text, ZoneInfo("America/New_York"), TODAY) == text
    assert in_user_time("Noon ET", ZoneInfo("Europe/Berlin"), TODAY) == "Noon ET"
    berlin = in_user_time("Dec 27, noon ET", ZoneInfo("Europe/Berlin"), TODAY)
    assert berlin == "Dec 27, 6:00 PM CET (noon ET)"
    # Phoenix keeps one time all year, so the day decides.
    phoenix = ZoneInfo("America/Phoenix")
    assert in_user_time(text, phoenix, TODAY) == text
    assert in_user_time(f"Dec 27, {text}", phoenix, TODAY) == "Dec 27, 6:00 PM MST (8 p.m. ET)"


def test_the_names_of_zones() -> None:
    assert zone_label(DENVER) == "MT"
    assert zone_name(DENVER) == "Mountain time (MT)"
    assert zone_name(ZoneInfo("Europe/Berlin")) == "the time of Berlin"
    assert zone_label(ZoneInfo("Asia/Dubai")) == "in the time of Dubai"
    for name in ("ET", "eastern", "Eastern time", "EST", "US/Eastern", "America/New_York"):
        zone = named_zone(name)
        assert zone is not None
        assert zone_label(zone) == "ET"
    assert named_zone("IST") is None


def test_a_long_page_takes_no_time() -> None:
    """A search for times must not go back and forth over a page of numbers."""
    for text in ("1, 2, 3, 4, 5, 6 " * 4_000, "1 to " * 15_000, "12 p.m. and " * 6_000):
        in_user_time(text, DENVER, TODAY)


def test_converting_one_time() -> None:
    eastern = ZoneInfo("America/New_York")
    assert convert_clock("12:15 am", [eastern, DENVER], None, TODAY) == [
        "Sat, Dec 26, 12:15 AM ET is Fri, Dec 25, 10:15 PM MT",
        "Sat, Dec 26, 12:15 AM MT is Sat, Dec 26, 2:15 AM ET",
    ]
    for unclear in ("7", "soon", "25:00"):
        with pytest.raises(ToolError):
            convert_clock(unclear, [eastern, DENVER], None, TODAY)
