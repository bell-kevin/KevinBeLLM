# SPDX-License-Identifier: AGPL-3.0-or-later
"""The lookups that are worked out on this server: sums, units, and dates."""

from __future__ import annotations

from datetime import UTC, date, datetime
from fractions import Fraction

import pytest

from app.calculator import MAX_EXPRESSION_CHARS, calculate
from app.conversions import CurrencyPair, convert, exchanged
from app.dates import clock, compare, easter, known_zone
from app.tool_error import ToolError


@pytest.mark.parametrize(
    ("expression", "result"),
    [
        ("15% of 80", "12"),
        ("18% * 64", "11.52"),
        ("$45.50 * 20%", "9.1"),
        ("0.1 + 0.2", "0.3"),
        ("-2^2", "-4"),
        ("2^3^2", "512"),
        ("2**-3", "0.125"),
        ("100 / 3 * 3", "100"),
        ("1,234.5 * 3", "3,703.5"),
        ("3 x 4", "12"),
        ("12 ÷ 4 =", "3"),
        ("√16 + 1", "5"),
        ("sqrt(2)", "1.41421356237"),
        ("27^(1/3)", "3"),
        ("cbrt(-27)", "-3"),
        ("log10(1000)", "3"),
        ("sin(pi)", "0"),
        ("cos(rad(60))", "0.5"),
        ("round(2.5)", "3"),
        ("round(2.675, 2)", "2.68"),
        ("mod(-7, 3)", "2"),
        ("10 mod 3", "1"),
        ("20!", "2,432,902,008,176,640,000"),
        ("comb(52, 5)", "2,598,960"),
        ("mean(1, 2, 3, 4)", "2.5"),
        ("50% + 25%", "0.75"),
        # Daily interest: the exact answer has more digits than anyone could read.
        ("10000 * (1 + 0.0525/365)^3650", "16,903.950293"),
        ("100!", "9.33262154439 × 10^157"),
        ("1.5e-9 * 2", "0.000000003"),
    ],
)
def test_sums(expression: str, result: str) -> None:
    assert calculate(expression)["result"] == result


def test_a_repeating_decimal_comes_with_its_fraction() -> None:
    assert calculate("2/3") == {
        "expression": "2/3",
        "result": "0.666666666667",
        "exact": False,
        "exact_fraction": "2/3",
    }


@pytest.mark.parametrize(
    ("expression", "advice"),
    [
        # Two readings: the reply says how to write each instead of picking one.
        ("10 % 3", "mod(10, 3)"),
        ("80 + 15%", "80 * 1.15"),
        ("log(100)", "log10"),
        ("max(1,234)", "two ways"),
        ("2(3 + 4)", "*"),
        ("5!!", "factorial"),
        ("1/0", "zero"),
        ("sqrt(-4)", "real number"),
        ("(-1)^0.5", "real number"),
        ("tan(pi/2)", "not defined"),
        ("9^9^9", "too large"),
        ("exp(1000)", "too large"),
        ("99999!", "too large"),
        ("comb(10000, 5000)", "too large"),
        ("(" * 200 + "1" + ")" * 200, "nested"),
        ("-" * 400 + "1", "nested"),
        ("__import__('os')", "cannot read"),
        ("open(1)", "no 'open'"),
        ("nan", "no 'nan'"),
        ("3 +", "incomplete"),
        ("", "no calculation"),
        ("1" * (MAX_EXPRESSION_CHARS + 1), "longer than"),
    ],
)
def test_sums_that_are_refused_say_why(expression: str, advice: str) -> None:
    with pytest.raises(ToolError) as refused:
        calculate(expression)
    assert advice in str(refused.value)


@pytest.mark.parametrize(
    ("amount", "source", "target", "result"),
    [
        (10, "miles", "km", "16.09344"),
        (72, "F", "°C", "22.2222222"),
        (-40, "celsius", "fahrenheit", "-40"),
        (1, "gallon", "cups", "16"),
        (5, "pounds", "kg", "2.26796185"),
        (16, "oz", "g", "453.59237"),
        # The same word is a volume when the other unit is one.
        (8, "oz", "cups", "1"),
        (1, "acre", "sq ft", "43,560"),
        (100, "Mbps", "MB/s", "12.5"),
        (100, "Mb", "MB", "12.5"),
        (30, "mpg", "L/100km", "7.84048611"),
        ("1,500", "litres", "m³", "1.5"),
        (45.1, "minutes", "seconds", "2,706"),
    ],
)
def test_units(amount: object, source: str, target: str, result: str) -> None:
    converted = convert(amount, source, target)
    assert isinstance(converted, dict)
    assert converted["result"] == result


@pytest.mark.parametrize(
    ("source", "target", "base", "quote"),
    [
        ("dollars", "euros", "USD", "EUR"),
        ("U.S. dollars", "Mexican pesos", "USD", "MXN"),
        ("pounds", "USD", "GBP", "USD"),
        ("cad", "¥", "CAD", "JPY"),
    ],
)
def test_currencies_are_recognized(source: str, target: str, base: str, quote: str) -> None:
    assert convert(20, source, target) == CurrencyPair(Fraction(20), base, quote)


def test_money_is_rounded_to_its_smallest_coin() -> None:
    assert exchanged(CurrencyPair(Fraction(1500), "USD", "EUR"), 0.93502) == "1,402.53"
    assert exchanged(CurrencyPair(Fraction(50), "USD", "JPY"), 161.95) == "8,098"
    assert exchanged(CurrencyPair(Fraction(1), "IDR", "USD"), 0.0000612) == "0.0000612"


@pytest.mark.parametrize(
    ("amount", "source", "target", "advice"),
    [
        (5, "kg", "miles", "kg measures weight and miles measures length"),
        (5, "smoots", "feet", "smoots is not a unit"),
        (-500, "C", "F", "absolute zero"),
        (True, "m", "ft", "amount must be a number"),
        (float("nan"), "m", "ft", "amount must be a number"),
        ("a few", "m", "ft", "amount must be a number"),
        (5, "usd", "dollars", "the same"),
    ],
)
def test_conversions_that_make_no_sense(
    amount: object, source: str, target: str, advice: str
) -> None:
    with pytest.raises(ToolError) as refused:
        convert(amount, source, target)
    assert advice in str(refused.value)


TODAY = date(2026, 12, 26)


@pytest.mark.parametrize(
    ("wanted", "iso_date"),
    [
        ("Thanksgiving 2027", "2027-11-25"),
        ("thanksgiving", "2027-11-25"),
        # Yesterday's Christmas is over, so the next one is meant.
        ("Christmas", "2027-12-25"),
        ("Christmas 2026", "2026-12-25"),
        ("Easter 2027", "2027-03-28"),
        ("Mother’s Day", "2027-05-09"),
        ("the 4th of July", "2027-07-04"),
        ("Memorial Day", "2027-05-31"),
        ("New Year's Eve", "2026-12-31"),
        ("Pioneer Day", "2027-07-24"),
        ("July 20, 1969", "1969-07-20"),
        ("20 July 1969", "1969-07-20"),
        ("Feb 29", "2028-02-29"),
        ("2027-01-30", "2027-01-30"),
        ("tomorrow", "2026-12-27"),
    ],
)
def test_dates_and_holidays(wanted: str, iso_date: str) -> None:
    assert compare(TODAY, wanted, None, None)["iso_date"] == iso_date


def test_the_distance_between_dates() -> None:
    assert compare(TODAY, "July 20, 1969", None, None) == {
        "date": "Sunday, July 20, 1969",
        "iso_date": "1969-07-20",
        "days_between": 20_978,
        "direction": "before",
        "as_years_months_days": "57 years, 5 months, 6 days",
    }
    assert compare(TODAY, None, None, 90)["date"] == "Friday, March 26, 2027"
    since = compare(TODAY, None, "2024-02-29", None)
    assert since["counted_from"] == "Thursday, February 29, 2024"
    assert since["as_years_months_days"] == "2 years, 9 months, 27 days"
    assert compare(TODAY, "today", None, None)["note"] == "That is today."
    # A month that is shorter than the one counted from.
    assert compare(TODAY, "2024-03-01", "2024-01-31", None)["as_years_months_days"] == (
        "1 month, 1 day"
    )


@pytest.mark.parametrize("wanted", ["someday", "2027-02-30", "February 30, 2027", "13/45/2027"])
def test_dates_that_do_not_exist(wanted: str) -> None:
    with pytest.raises(ToolError):
        compare(TODAY, wanted, None, None)


def test_the_edges_of_the_calendar() -> None:
    assert compare(TODAY, "9998-12-31", None, None)["date"] == "Thursday, December 31, 9998"
    with pytest.raises(ToolError):
        compare(TODAY, None, "9999-12-30", 5)
    with pytest.raises(ToolError):
        compare(TODAY, None, None, 10**9)


def test_easter_against_the_published_dates() -> None:
    published = {1818: (3, 22), 1961: (4, 2), 2024: (3, 31), 2026: (4, 5), 2038: (4, 25)}
    assert {year: (easter(year).month, easter(year).day) for year in published} == published


def test_the_clock_follows_the_time_zone() -> None:
    now = datetime(2026, 12, 27, 1, 5, tzinfo=UTC)
    denver = known_zone("America/Denver")
    assert denver is not None
    assert clock(denver, now) == {
        "date": "Saturday, December 26, 2026",
        "time": "6:05 PM",
        "time_24_hour": "18:05",
        "utc_offset": "-07:00",
    }
    for unknown in (None, "", "Mars/Olympus", "../../etc/passwd", "America"):
        assert known_zone(unknown) is None
