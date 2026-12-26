# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exact unit conversions, and the names people use for currencies.

Unit factors are the legal definitions, so nothing here is measured or looked up. A
currency pair is only recognized here; its rate comes from the live-tools service.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .calculator import describe
from .tool_error import ToolError


F = Fraction


@dataclass(frozen=True, slots=True)
class Unit:
    group: str
    # How many of the group's base unit one of these is.
    size: Fraction
    label: str


_UNITS: dict[str, list[Unit]] = {}


def _add(group: str, size: Fraction | int | str, label: str, *names: str) -> None:
    unit = Unit(group, F(size), label)
    for name in (label, *names):
        _UNITS.setdefault(name, []).append(unit)


_INCH = F("0.0254")
_FOOT, _YARD, _MILE = _INCH * 12, _INCH * 36, F("1609.344")
_POUND = F("0.45359237")
_GALLON = _INCH**3 * 231
_CUP = _GALLON / 16

for _size, _label, *_names in (
    (F(1, 1_000_000_000), "nanometers", "nanometer", "nm"),
    (F(1, 1_000_000), "micrometers", "micrometer", "micron", "microns", "um", "µm"),
    (F(1, 1000), "millimeters", "millimeter", "mm"),
    (F(1, 100), "centimeters", "centimeter", "cm"),
    (1, "meters", "meter", "m"),
    (1000, "kilometers", "kilometer", "km", "kms"),
    (_INCH, "inches", "inch", "in", '"'),
    (_FOOT, "feet", "foot", "ft", "'"),
    (_YARD, "yards", "yard", "yd", "yds"),
    (_MILE, "miles", "mile", "mi"),
    (1852, "nautical miles", "nautical mile", "nmi"),
    (149_597_870_700, "astronomical units", "astronomical unit", "au"),
    (9_460_730_472_580_800, "light-years", "light-year", "light year", "light years", "ly"),
):
    _add("length", _size, _label, *_names)
for _size, _label, *_names in (
    (F(1, 1_000_000), "milligrams", "milligram", "mg"),
    (F(1, 1000), "grams", "gram", "g"),
    (1, "kilograms", "kilogram", "kilo", "kilos", "kg", "kgs"),
    (1000, "metric tons", "metric ton", "tonne", "tonnes"),
    (_POUND / 16, "ounces", "ounce", "oz"),
    (_POUND, "pounds", "pound", "lb", "lbs"),
    (_POUND * 14, "stone", "st"),
    (_POUND * 2000, "US tons", "us ton", "us tons", "ton", "tons", "short ton", "short tons"),
):
    _add("weight", _size, _label, *_names)
for _size, _label, *_names in (
    (F(1, 1000), "milliliters", "milliliter", "ml", "cc", "cubic centimeter", "cubic centimeters"),
    (1, "liters", "liter", "l"),
    (1000, "cubic meters", "cubic meter", "m3"),
    (_CUP * 1000 / 48, "teaspoons", "teaspoon", "tsp"),
    (_CUP * 1000 / 16, "tablespoons", "tablespoon", "tbsp"),
    (_CUP * 1000 / 8, "fluid ounces", "fluid ounce", "fl oz", "floz"),
    (_CUP * 1000, "cups", "cup"),
    (_CUP * 2000, "pints", "pint", "pt"),
    (_CUP * 4000, "quarts", "quart", "qt"),
    (_GALLON * 1000, "gallons", "gallon", "gal", "us gallon", "us gallons"),
    (F("4.54609"), "imperial gallons", "imperial gallon", "uk gallon", "uk gallons"),
    (_INCH**3 * 1000, "cubic inches", "cubic inch", "in3"),
    (_FOOT**3 * 1000, "cubic feet", "cubic foot", "ft3"),
    (_YARD**3 * 1000, "cubic yards", "cubic yard", "yd3"),
):
    _add("volume", _size, _label, *_names)
# A recipe's "ounces" of milk are fluid ounces when the other unit is a volume.
_UNITS["ounces"].append(_UNITS["fluid ounces"][0])
_UNITS["ounce"].append(_UNITS["fluid ounces"][0])
_UNITS["oz"].append(_UNITS["fluid ounces"][0])
for _size, _label, *_names in (
    (F(1, 10_000), "square centimeters", "square centimeter", "sq cm", "cm2"),
    (1, "square meters", "square meter", "sq m", "m2"),
    (1_000_000, "square kilometers", "square kilometer", "sq km", "km2"),
    (_INCH**2, "square inches", "square inch", "sq in", "in2"),
    (_FOOT**2, "square feet", "square foot", "sq ft", "sqft", "ft2"),
    (_YARD**2, "square yards", "square yard", "sq yd", "yd2"),
    (_MILE**2, "square miles", "square mile", "sq mi", "mi2"),
    (_YARD**2 * 4840, "acres", "acre", "ac"),
    (10_000, "hectares", "hectare", "ha"),
):
    _add("area", _size, _label, *_names)
for _size, _label, *_names in (
    (_MILE / 3600, "miles per hour", "mile per hour", "mph", "mi/h"),
    (F(1000, 3600), "kilometers per hour", "kilometer per hour", "km/h", "kph", "kmh"),
    (1, "meters per second", "meter per second", "m/s", "mps"),
    (_FOOT, "feet per second", "foot per second", "ft/s", "fps"),
    (F(1852, 3600), "knots", "knot", "kn", "kt", "kts"),
):
    _add("speed", _size, _label, *_names)
for _size, _label, *_names in (
    (F(1, 1000), "milliseconds", "millisecond", "ms"),
    (1, "seconds", "second", "sec", "secs", "s"),
    (60, "minutes", "minute", "min", "mins"),
    (3600, "hours", "hour", "hr", "hrs", "h"),
    (86_400, "days", "day"),
    (604_800, "weeks", "week"),
):
    _add("time", _size, _label, *_names)
for _size, _label, *_names in (
    (1, "bits", "bit"),
    (1000, "kilobits", "kilobit", "kbit"),
    (10**6, "megabits", "megabit", "mbit"),
    (10**9, "gigabits", "gigabit", "gbit"),
    (8, "bytes", "byte"),
    (8 * 10**3, "kilobytes", "kilobyte", "kb"),
    (8 * 10**6, "megabytes", "megabyte", "mb"),
    (8 * 10**9, "gigabytes", "gigabyte", "gb"),
    (8 * 10**12, "terabytes", "terabyte", "tb"),
    (8 * 10**15, "petabytes", "petabyte", "pb"),
    (8 * 2**10, "kibibytes", "kibibyte", "kib"),
    (8 * 2**20, "mebibytes", "mebibyte", "mib"),
    (8 * 2**30, "gibibytes", "gibibyte", "gib"),
    (8 * 2**40, "tebibytes", "tebibyte", "tib"),
):
    _add("data size", _size, _label, *_names)
for _size, _label, *_names in (
    (10**3, "kilobits per second", "kbps", "kbit/s"),
    (10**6, "megabits per second", "mbps", "mbit/s"),
    (10**9, "gigabits per second", "gbps", "gbit/s"),
    (8 * 10**3, "kilobytes per second", "kb/s"),
    (8 * 10**6, "megabytes per second", "mb/s"),
    (8 * 10**9, "gigabytes per second", "gb/s"),
):
    _add("data rate", _size, _label, *_names)
for _size, _label, *_names in (
    (1, "joules", "joule", "j"),
    (1000, "kilojoules", "kilojoule", "kj"),
    (F("4184"), "food calories", "food calorie", "calories", "calorie", "kilocalories", "kcal", "cal"),
    (3600, "watt-hours", "watt-hour", "watt hours", "watt hour", "wh"),
    (3_600_000, "kilowatt-hours", "kilowatt-hour", "kilowatt hours", "kilowatt hour", "kwh"),
    (F("1055.05585262"), "BTU", "btu", "btus"),
):
    _add("energy", _size, _label, *_names)
_HORSEPOWER = _FOOT * 550 * _POUND * F("9.80665")
for _size, _label, *_names in (
    (1, "watts", "watt", "w"),
    (1000, "kilowatts", "kilowatt", "kw"),
    (_HORSEPOWER, "horsepower", "hp"),
):
    _add("power", _size, _label, *_names)
_PSI = _POUND * F("9.80665") / _INCH**2
for _size, _label, *_names in (
    (1, "pascals", "pascal", "pa"),
    (100, "millibars", "millibar", "mbar", "hpa", "hectopascals"),
    (1000, "kilopascals", "kilopascal", "kpa"),
    (100_000, "bar", "bars"),
    (_PSI, "pounds per square inch", "psi"),
    (101_325, "atmospheres", "atmosphere", "atm"),
    (F("133.322387415"), "millimeters of mercury", "mmhg"),
    (F("133.322387415") * F("25.4"), "inches of mercury", "inhg"),
):
    _add("pressure", _size, _label, *_names)
for _label, *_names in (
    ("degrees Fahrenheit", "f", "fahrenheit", "degree f", "degrees f", "degrees fahrenheit"),
    ("degrees Celsius", "c", "celsius", "centigrade", "degree c", "degrees c", "degrees celsius"),
    ("kelvin", "k", "kelvins"),
):
    _add("temperature", 1, _label, *_names)
for _label, *_names in (
    ("miles per gallon", "mile per gallon", "mpg"),
    ("liters per 100 km", "l/100km", "l/100 km", "liters per 100 kilometers"),
    ("kilometers per liter", "km/l", "kpl"),
):
    _add("fuel economy", 1, _label, *_names)

# Capitals are the only difference between bits and bytes here.
_CASE_SENSITIVE = {
    "Kb": "kilobits", "kb": "kilobytes", "Mb": "megabits", "Gb": "gigabits",
}  # fmt: skip

CURRENCIES: dict[str, tuple[str, ...]] = {
    "USD": ("$", "dollar", "us dollar", "american dollar", "buck"),
    "EUR": ("€", "euro"),
    "GBP": ("£", "pound", "british pound", "pound sterling", "pounds sterling", "quid"),
    "JPY": ("¥", "yen", "japanese yen"),
    "CAD": ("canadian dollar",),
    "AUD": ("australian dollar",),
    "NZD": ("new zealand dollar",),
    "HKD": ("hong kong dollar",),
    "SGD": ("singapore dollar",),
    "MXN": ("peso", "mexican peso"),
    "PHP": ("philippine peso",),
    "CNY": ("yuan", "chinese yuan", "renminbi", "rmb"),
    "INR": ("rupee", "indian rupee"),
    "IDR": ("rupiah", "indonesian rupiah"),
    "CHF": ("franc", "swiss franc"),
    "KRW": ("won", "korean won", "south korean won"),
    "BRL": ("reai", "brazilian real", "brazilian reai"),
    "SEK": ("swedish krona", "swedish kronor"),
    "NOK": ("norwegian krone", "norwegian kroner"),
    "DKK": ("danish krone", "danish kroner"),
    "ISK": ("icelandic krona", "icelandic kronur"),
    "PLN": ("zloty", "polish zloty"),
    "CZK": ("czech koruna",),
    "HUF": ("forint", "hungarian forint"),
    "RON": ("romanian leu",),
    "TRY": ("lira", "turkish lira"),
    "ILS": ("shekel", "israeli shekel"),
    "ZAR": ("rand", "south african rand"),
    "THB": ("baht", "thai baht"),
    "MYR": ("ringgit", "malaysian ringgit"),
}
_CURRENCY_NAMES = {name: code for code, names in CURRENCIES.items() for name in names}
_NO_CENTS = frozenset({"JPY", "KRW", "IDR", "HUF", "ISK"})


def _normal(name: str) -> str:
    text = name.strip().casefold().replace("²", "2").replace("³", "3").replace("^", "")
    text = re.sub(r"litre", "liter", re.sub(r"metre", "meter", text))
    text = re.sub(r"\bu\.s\.\s*", "us ", text)
    text = re.sub(r"°\s*", "", text).rstrip(".")
    return re.sub(r"\s+", " ", text)


def _units(name: str) -> list[Unit]:
    if spelled := _CASE_SENSITIVE.get(name.strip()):
        return _UNITS[spelled]
    normal = _normal(name)
    return _UNITS.get(normal) or _UNITS.get(normal.replace("sq. ", "sq ")) or []


def _currency(name: str) -> str | None:
    text = _normal(name)
    code = _CURRENCY_NAMES.get(text) or _CURRENCY_NAMES.get(text.removesuffix("s"))
    if code:
        return code
    return text.upper() if re.fullmatch(r"[a-z]{3}", text) else None


def _amount(value: Any) -> Fraction:
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").lstrip("$€£¥")
        if re.fullmatch(r"-?\d{1,15}(?:\.\d{1,15})?", cleaned):
            return Fraction(cleaned)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        if math.isfinite(value) and abs(value) <= 1e15:
            # Through its text, so 45.1 is 45.1 and not the nearest binary number.
            return Fraction(repr(value))
    raise ToolError("amount must be a number, like 45.5")


def _to_kelvin(value: Fraction, label: str) -> Fraction:
    if label == "degrees Fahrenheit":
        return (value - 32) * F(5, 9) + F("273.15")
    return value + F("273.15") if label == "degrees Celsius" else value


def _from_kelvin(value: Fraction, label: str) -> Fraction:
    if label == "degrees Fahrenheit":
        return (value - F("273.15")) * F(9, 5) + 32
    return value - F("273.15") if label == "degrees Celsius" else value


def _km_per_liter(value: Fraction, label: str) -> Fraction:
    if value <= 0:
        raise ToolError("Fuel economy must be more than zero")
    if label == "miles per gallon":
        return value * _MILE / 1000 / (_GALLON * 1000)
    return 100 / value if label == "liters per 100 km" else value


def _convert(value: Fraction, source: Unit, target: Unit) -> Fraction:
    if source.group == "temperature":
        kelvin = _to_kelvin(value, source.label)
        if kelvin < 0:
            raise ToolError("That is colder than absolute zero")
        return _from_kelvin(kelvin, target.label)
    if source.group == "fuel economy":
        economy = _km_per_liter(value, source.label)
        if target.label == "miles per gallon":
            return economy * 1000 / _MILE * (_GALLON * 1000)
        return 100 / economy if target.label == "liters per 100 km" else economy
    return value * source.size / target.size


@dataclass(frozen=True, slots=True)
class CurrencyPair:
    amount: Fraction
    base: str
    quote: str


def convert(amount: Any, from_unit: str, to_unit: str) -> dict[str, object] | CurrencyPair:
    """Convert between units, or name the currency pair that needs a live rate."""
    value = _amount(amount)
    sources, targets = _units(from_unit), _units(to_unit)
    for source in sources:
        for target in targets:
            if source.group == target.group:
                result = describe(_convert(value, source, target), 9, longest=12)
                return {
                    "amount": describe(value)["result"],
                    "from": source.label,
                    "to": target.label,
                    "result": result["result"],
                    "exact": result["exact"],
                }
    base, quote = _currency(from_unit), _currency(to_unit)
    if base and quote:
        if base == quote:
            raise ToolError("Both currencies are the same")
        return CurrencyPair(value, base, quote)
    for name, known in ((from_unit, sources or base), (to_unit, targets or quote)):
        if not known:
            raise ToolError(
                f"{name.strip()[:40]} is not a unit or currency known here. "
                "Try its usual name, like miles, or a three-letter currency code"
            )
    first = sources[0].group if sources else "money"
    second = targets[0].group if targets else "money"
    raise ToolError(f"{from_unit} measures {first} and {to_unit} measures {second}")


def exchanged(pair: CurrencyPair, rate: float) -> str:
    """The amount in the other currency, rounded to its smallest coin."""
    places = 0 if pair.quote in _NO_CENTS else 2
    total = pair.amount * Fraction(repr(rate))
    if total and abs(total) < Fraction(1, 10**places):
        return str(describe(total, 4)["result"])
    return f"{float(round(total, places)):,.{places}f}"
